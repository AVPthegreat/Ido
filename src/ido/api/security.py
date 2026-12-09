"""HTTP hardening for every response (spec: API Security).

- secure headers (nosniff, frame denial, referrer, CSP, HSTS in prod)
- CORS only for the configured dashboard origins (IDO_CORS_ORIGINS)
- request body cap on /api/v1 JSON endpoints (webhooks keep GitHub's own cap)
- /api/v1 responses are never cached by browsers or proxies
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from ido.core.config import get_settings

_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")
_API_CSP = "default-src 'none'; frame-ancestors 'none'"


def install_security(app: FastAPI) -> None:
    settings = get_settings()
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
            expose_headers=["X-Request-Id", "Retry-After"],
            allow_credentials=False,  # bearer keys, never cookies
            max_age=600,
        )

    @app.middleware("http")
    async def secure_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if (
            path.startswith("/api/v1")
            and not path.startswith("/api/v1/webhooks")
            and request.method in ("POST", "PUT", "PATCH")
        ):
            length = request.headers.get("content-length")
            limit = get_settings().api_max_body_bytes
            if length is not None and (not length.isdigit() or int(length) > limit):
                return JSONResponse(
                    status_code=413,
                    content={
                        "error": {
                            "code": "PAYLOAD_TOO_LARGE",
                            "message": f"Request bodies are limited to {limit} bytes.",
                            "requestId": getattr(request.state, "request_id", "unknown"),
                        }
                    },
                )
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if not path.startswith(_DOCS_PATHS):
            headers.setdefault("Content-Security-Policy", _API_CSP)
        if path.startswith("/api/v1"):
            headers.setdefault("Cache-Control", "no-store")
        if get_settings().app_env == "prod":
            headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response


async def read_capped_body(request: Request, limit: int) -> bytes | None:
    """The raw body, or None once it is longer than `limit` bytes.

    Unauthenticated callers reach this before the signature check (the HMAC
    needs the whole body), so neither a lying Content-Length nor a chunked
    stream may make the API buffer more than `limit` bytes."""
    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > limit):
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)
