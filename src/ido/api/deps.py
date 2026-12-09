"""FastAPI dependency providers: readiness checks, DB session, admin auth."""

from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass

import redis as redis_lib
from fastapi import Header, HTTPException
from sqlalchemy import text

from ido.core.config import get_settings
from ido.db.session import get_engine
from ido.db.session import get_session as _get_session

logger = logging.getLogger("ido.api.health")

# re-export so routers can Depends(get_session) from one place
get_session = _get_session

log = logging.getLogger("ido.api.deps")

__all__ = [
    "ComponentHealth",
    "db_readiness",
    "redis_readiness",
    "get_session",
    "require_admin",
]


@dataclass
class ComponentHealth:
    name: str
    ok: bool
    detail: str = "ok"  # public (/readyz): "ok" or the exception TYPE only


def _down(name: str, exc: Exception) -> ComponentHealth:
    """/readyz is public: anonymous callers get the exception type only. The
    message (hosts, ports, user names) goes to the API log."""
    log.warning("readiness check failed: %s: %s: %s", name, type(exc).__name__, exc)
    return ComponentHealth(name, False, type(exc).__name__)


def _down(name: str, exc: Exception) -> ComponentHealth:
    """/readyz is unauthenticated: it names the failure's class only. The message
    (host, port, database user) goes to the log (red team, docs/BREAK_REPORT.md)."""
    logger.warning("readiness: %s down: %s: %s", name, type(exc).__name__, exc)
    return ComponentHealth(name, False, type(exc).__name__)


def db_readiness() -> ComponentHealth:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - any failure means "down"
        return _down("postgres", exc)
    return ComponentHealth("postgres", True)


def redis_readiness() -> ComponentHealth:
    try:
        client = redis_lib.Redis.from_url(
            get_settings().redis_url, socket_connect_timeout=2, socket_timeout=2
        )
        client.ping()
    except Exception as exc:  # noqa: BLE001
        return _down("redis", exc)
    return ComponentHealth("redis", True)


def require_admin(authorization: str | None = Header(default=None)) -> None:
    """Static bearer token for /api/admin/*. Fail closed, constant-time compare."""
    settings = get_settings()
    if not settings.admin_token:
        raise HTTPException(status_code=503, detail="admin endpoints disabled (no ADMIN_TOKEN)")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    if not hmac.compare_digest(authorization[len("Bearer ") :], settings.admin_token):
        raise HTTPException(status_code=403, detail="invalid token")
