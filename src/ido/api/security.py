"""HTTP hardening for every response (spec: API Security).

- secure headers (nosniff, frame denial, referrer, CSP, HSTS in prod)
- CORS only for the configured dashboard origins (IDO_CORS_ORIGINS)
- request body cap on /api/v1 JSON endpoints (webhooks keep GitHub's own cap)
- /api/v1 responses are never cached by browsers or proxies
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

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

    # inside secure_headers, so a 413 still gets the secure headers
    app.add_middleware(ApiBodyCapMiddleware)

    @app.middleware("http")
    async def secure_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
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


def _capped(scope: Scope) -> bool:
    path = scope.get("path", "")
    return (
        path.startswith("/api/v1")
        and not path.startswith("/api/v1/webhooks")
        and scope.get("method") in ("POST", "PUT", "PATCH")
    )


class ApiBodyCapMiddleware:
    """`IDO_API_MAX_BODY_BYTES` on /api/v1 JSON bodies, chunked ones included.

    The check used to read only Content-Length, so a chunked body (no
    Content-Length) of any size reached the JSON parser (review of PR #47). This
    pure ASGI middleware wraps ``receive``: it buffers at most the limit (64 KB by
    default), answers 413 the moment the body is longer, and replays the buffered
    body to the app. A lying or malformed Content-Length is refused up front."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _capped(scope):
            await self.app(scope, receive, send)
            return
        limit = get_settings().api_max_body_bytes
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        length = headers.get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > limit):
            await _too_large(scope, receive, send, limit)
            return
        chunks: list[bytes] = []
        size = 0
        tail: Message | None = None  # a disconnect seen while reading
        while True:
            message = await receive()
            if message["type"] != "http.request":
                tail = message
                break
            body = message.get("body", b"")
            size += len(body)
            if size > limit:
                await _too_large(scope, receive, send, limit)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                if tail is not None:
                    return tail
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


async def _too_large(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
    state: Any = scope.get("state") or {}
    request_id = state.get("request_id", "unknown") if isinstance(state, dict) else "unknown"
    response = JSONResponse(
        status_code=413,
        content={
            "error": {
                "code": "PAYLOAD_TOO_LARGE",
                "message": f"Request bodies are limited to {limit} bytes.",
                "requestId": request_id,
            }
        },
    )
    await response(scope, receive, send)
