"""Shared fixtures: isolated settings + sqlite DB per test, signature helpers."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest

# Environment must be pinned BEFORE any ido import touches get_settings().
_TEST_ENV = {
    "IDO_APP_ENV": "test",
    "IDO_DATABASE_URL": "",  # filled per-test below
    "IDO_REDIS_URL": "redis://localhost:6399/9",  # never touched: enqueue is faked
    "IDO_GITHUB_WEBHOOK_SECRET": "test-secret",
    "IDO_ADMIN_TOKEN": "test-admin-token",
    "IDO_LLM_MODEL": "test-model",
    "IDO_LLM_API_KEY": "",
    # Production default is the multi pipeline; the long-standing single-
    # pipeline tests pin "single" explicitly, multi tests set "multi".
    "IDO_PIPELINE": "single",
}


_PG_URL = os.environ.get("IDO_TEST_POSTGRES_URL", "")


def _reset_caches() -> None:
    from ido.core.config import get_settings
    from ido.db import session as db_session

    get_settings.cache_clear()
    db_session._engine = None
    db_session._session_factory = None
    # per-process caches keyed by commit sha: tests reuse shas with other contents
    from ido.review import content_cache, repo_context

    content_cache.clear()
    repo_context.clear_caches()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path, None, None]:
    """Every test gets fresh settings bound to its own sqlite file."""
    db_file = tmp_path / "test.db"
    for key, value in _TEST_ENV.items():
        monkeypatch.setenv(key, value)
    # (an earlier version filled EVERY empty value with the sqlite URL, which
    # silently gave tests a non-empty IDO_LLM_API_KEY)
    # opt-in: IDO_TEST_POSTGRES_URL runs the DB tests on a throwaway Postgres
    # (each test starts from an empty schema; see docs/proof.md)
    monkeypatch.setenv("IDO_DATABASE_URL", _PG_URL or f"sqlite:///{db_file}")
    # guard against a real .env in cwd leaking into tests
    monkeypatch.chdir(tmp_path)
    _reset_caches()
    yield tmp_path
    _reset_caches()


@pytest.fixture
def db_session(isolated_env: Path):
    """A session on a fresh schema-confirmed sqlite database."""
    from sqlalchemy.orm import sessionmaker

    import ido.db.models  # noqa: F401 - register all tables on Base
    from ido.db.base import Base
    from ido.db.session import get_engine

    if _PG_URL:
        Base.metadata.drop_all(get_engine())
    Base.metadata.create_all(get_engine())
    factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def proof_queue() -> Generator[list[str], None, None]:
    """Proof jobs are queued here (review ids), never on Redis; a test runs
    them itself with ido.proof.jobs.run_proof_job_with (the job is "held")."""
    from ido.proof import jobs

    queued: list[str] = []
    jobs.set_enqueuer(queued.append)
    yield queued
    jobs.set_enqueuer(None)


@pytest.fixture
def golden_webhook() -> dict:
    """A faithful synthetic pull_request.opened payload (records real ones into
    eval/datasets/fixtures/ as they arrive)."""
    import json

    fixture = Path(__file__).parent / "fixtures" / "webhook_pr_opened.json"
    return json.loads(fixture.read_text(encoding="utf-8"))


@pytest.fixture
def signed_headers():
    import uuid

    from ido.github.webhook import compute_signature

    def _make(body: bytes, secret: str = "test-secret") -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": f"d-{uuid.uuid4().hex[:16]}",
            "X-Hub-Signature-256": compute_signature(secret, body),
        }

    return _make
