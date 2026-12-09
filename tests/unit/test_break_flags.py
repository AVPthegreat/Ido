"""Red team (docs/BREAK_REPORT.md): every risky feature is OFF on a fresh install.

A Settings built with no environment and no .env file must keep production
auto-fix/auto-merge, the proof sandbox, the money guard, check runs, self-serve
billing, live billing and the Martian bench off; and the prodfix auto-merge
gates must keep their safe defaults.
"""

from __future__ import annotations

import os

import pytest

from ido.core.config import Settings

OFF_BY_DEFAULT = (
    "prodfix_enabled",
    "proof_enabled",
    "moneyguard_enabled",
    "check_run_enabled",
    "self_serve_enabled",
    "billing_live",
    "martian_bench_enabled",
    "codeql_enabled",
    "paused",
    "prodfix_kill_switch",  # the kill switch is not needed while prodfix is off
)


@pytest.fixture
def bare(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for key in list(os.environ):
        if key.startswith("IDO_"):
            monkeypatch.delenv(key)
    return Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize("flag", OFF_BY_DEFAULT)
def test_flag_is_off_on_a_fresh_install(bare: Settings, flag: str) -> None:
    assert getattr(bare, flag) is False


def test_prodfix_auto_merge_defaults_are_the_safe_ones(bare: Settings) -> None:
    assert bare.prodfix_auto_merge_threshold >= 0.9
    assert bare.prodfix_auto_merge_max_diff_lines <= 60
    assert bare.prodfix_secrets_key == ""  # no key = intake answers 404
    assert bare.proof_require_landlock is True
    assert bare.github_webhook_secret == ""  # no secret = webhook answers 503 (fail closed)
    assert bare.admin_token == ""  # no token = admin API answers 503


def test_prodfix_intake_is_404_while_the_feature_is_off(db_session) -> None:
    from fastapi.testclient import TestClient

    from ido.api.app import app

    with TestClient(app) as c:
        resp = c.post("/api/webhooks/errors/anykey", content=b"{}")
    assert resp.status_code == 404
