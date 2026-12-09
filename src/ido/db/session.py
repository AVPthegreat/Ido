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
    slow or hung database fails a request or a job visibly instead of hanging it.

    ``connect_args`` REPLACE the same keys of the URL's query string in
    SQLAlchemy, so an ``options=`` already in ``IDO_DATABASE_URL`` (a
    ``search_path``, say) is kept: the statement timeout goes first and the URL's
    own ``-c`` settings after it, so an explicit ``statement_timeout`` in the URL
    still wins. A ``connect_timeout`` in the URL wins over the setting too.

    Poolers such as PgBouncer or Supavisor (transaction mode) refuse the
    ``options`` startup parameter: set ``IDO_DB_STATEMENT_TIMEOUT_MS=0`` there and
    put the timeout on the role instead (docs/configuration.md)."""
    if not database_url.startswith("postgresql"):
        return {}
    from sqlalchemy.engine import make_url

    settings = get_settings()
    query = make_url(database_url).query
    args: dict[str, object] = {}
    if settings.db_connect_timeout_seconds > 0 and "connect_timeout" not in query:
        args["connect_timeout"] = settings.db_connect_timeout_seconds
    if settings.db_statement_timeout_ms > 0:
        existing = query.get("options")
        if isinstance(existing, tuple):
            existing = " ".join(existing)
        ours = f"-c statement_timeout={settings.db_statement_timeout_ms}"
        args["options"] = f"{ours} {existing}".strip() if existing else ours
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
