"""FastAPI dependency providers: readiness checks, DB session, admin auth (Phase 1+)."""

from __future__ import annotations

from dataclasses import dataclass

import redis as redis_lib
from sqlalchemy import text

from ido.core.config import get_settings
from ido.db.session import get_engine


@dataclass
class ComponentHealth:
    name: str
    ok: bool
    detail: str = "ok"


def db_readiness() -> ComponentHealth:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - any failure means "down"
        return ComponentHealth("postgres", False, f"{type(exc).__name__}: {exc}"[:200])
    return ComponentHealth("postgres", True)


def redis_readiness() -> ComponentHealth:
    try:
        client = redis_lib.Redis.from_url(
            get_settings().redis_url, socket_connect_timeout=2, socket_timeout=2
        )
        client.ping()
    except Exception as exc:  # noqa: BLE001
        return ComponentHealth("redis", False, f"{type(exc).__name__}: {exc}"[:200])
    return ComponentHealth("redis", True)
