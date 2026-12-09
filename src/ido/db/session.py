"""Lazy engine/session factory.

Engines are created on first use so importing the app (tests, CLI) never
requires a live Postgres. `get_session` is the FastAPI dependency.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import cast

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from ido.core.config import get_settings

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def connect_args(database_url: str) -> dict[str, object]:
    """Driver options: a bounded connect and statement time on Postgres, so a
    slow or hung database fails a request or a job visibly instead of hanging it."""
    if not database_url.startswith("postgresql"):
        return {}
    settings = get_settings()
    args: dict[str, object] = {}
    if settings.db_connect_timeout_seconds > 0:
        args["connect_timeout"] = settings.db_connect_timeout_seconds
    if settings.db_statement_timeout_ms > 0:
        args["options"] = f"-c statement_timeout={settings.db_statement_timeout_ms}"
    return args


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        url = get_settings().database_url
        _engine = create_engine(url, pool_pre_ping=True, connect_args=connect_args(url))
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _session_factory


def get_session() -> Generator[Session, None, None]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def reset_engine() -> None:
    """Dispose cached engine/session (used by tests that swap settings)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = cast(sessionmaker[Session], None)
