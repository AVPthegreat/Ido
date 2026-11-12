"""FastAPI application factory."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from ido import __version__
from ido.api.metrics import HTTP
from ido.api.routers.admin import router as admin_router
from ido.api.routers.health import router as health_router
from ido.api.routers.ops import router as ops_router
from ido.api.routers.webhooks import router as webhook_router
from ido.core.ids import new_request_id
from ido.core.logging import setup_logging

logger = logging.getLogger("ido.api")


def create_app() -> FastAPI:
    setup_logging()
    app = FastAPI(
        title="Ido",
        description="Precision-first, verification-gated multi-agent code review platform.",
        version=__version__,
    )
    app.include_router(health_router)
    app.include_router(webhook_router)
    app.include_router(admin_router)
    app.include_router(ops_router)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id") or new_request_id()
        request.state.request_id = request_id
        start = time.perf_counter()
        response = await call_next(request)
        elapsed = time.perf_counter() - start
        duration_ms = elapsed * 1000
        route = request.scope.get("route")
        HTTP.observe(
            request.method,
            getattr(route, "path", "unmatched"),  # template, never raw ids
            response.status_code,
            elapsed,
        )
        response.headers["x-request-id"] = request_id
        logger.info(
            "%s %s -> %s %.1fms id=%s",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            request_id,
        )
        return response

    @app.exception_handler(Exception)
    async def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "unknown")
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "request_id": request_id}},
        )

    return app


app = create_app()
