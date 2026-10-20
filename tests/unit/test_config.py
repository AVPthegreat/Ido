"""Settings parsing: defaults, env overrides, .env independence in tests."""

from __future__ import annotations

from ido.core.config import Settings
from ido.core.ids import short_id


def test_defaults(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import os

    for key in list(os.environ):
        if key.startswith("IDO_"):
            monkeypatch.delenv(key, raising=False)
    settings = Settings(_env_file=None)
    assert settings.app_env == "dev"
    assert settings.worker_queues == "review,fix"
    assert settings.database_url.startswith("postgresql+psycopg://")


def test_env_prefix_override(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("IDO_APP_ENV", "test")
    monkeypatch.setenv("IDO_WORKER_QUEUES", "review,eval")
    settings = Settings(_env_file=None)
    assert settings.app_env == "test"
    assert settings.worker_queues == "review,eval"


def test_short_id_shape() -> None:
    value = short_id("F")
    assert value.startswith("F-")
    tail = value[2:]
    assert len(tail) == 5
    # no ambiguous characters
    assert not (set(tail) & set("01IO"))
