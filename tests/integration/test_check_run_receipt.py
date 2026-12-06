"""Receipt line + check run through the real pipelines (fake LLM, fake GitHub)."""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent
from ido.github.client import GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from tests.integration.test_multi_pipeline import _make_llm
from tests.integration.test_multi_pipeline import _run as _run_multi
from tests.integration.test_pipeline_flow import FILES, LLM_RESPONSE, PULL, _seed

RECEIPT_RE = re.compile(r"\*(\d+) findings? · cost \$\d+\.\d{3} · model (.+) · \d+s\*$")


def _run_single(db_session, gh: FakeGitHubClient, response: dict = LLM_RESPONSE):
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    result = run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=FakeLLM([response]),
        github=gh,
        repo_config=None,
    )
    return result


def _enable(monkeypatch: pytest.MonkeyPatch, fail_on: str = "critical") -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_CHECK_RUN_ENABLED", "true")
    monkeypatch.setenv("IDO_CHECK_RUN_FAIL_ON", fail_on)
    get_settings.cache_clear()


class TestSingle:
    def test_receipt_ends_the_summary_and_no_check_by_default(self, db_session) -> None:
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        _run_single(db_session, gh)
        post = next(c for c in gh.calls if c["op"] == "post_review")
        m = RECEIPT_RE.search(post["body"].splitlines()[-1])
        assert m and m.group(1) == "1" and m.group(2) == "fake-model"
        assert "](https://github.com/org/repo/blob/" in post["body"]  # file:line link
        assert not any(c["op"] == "create_check_run" for c in gh.calls)

    def test_check_run_on_head_sha(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        _enable(monkeypatch, fail_on="high")
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        _run_single(db_session, gh)
        check = next(c for c in gh.calls if c["op"] == "create_check_run")
        assert check["head_sha"] == PULL["head"]["sha"]
        assert check["output"]["title"] == "Ido: 1 issue (1 high)"
        assert check["conclusion"] == "failure"
        ops = [c["op"] for c in gh.calls]
        assert ops.index("create_check_run") > ops.index("post_review")
        actions = list(db_session.scalars(select(AuditEvent.action)))
        assert "check_run_created" in actions

    def test_clean_pr_one_line_and_success(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _enable(monkeypatch)
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        clean = {"findings": [], "injection_flag": False, "summary": "Looks good to me!"}
        _run_single(db_session, gh, clean)
        post = next(c for c in gh.calls if c["op"] == "post_review")
        lines = post["body"].splitlines()
        assert lines[0] == "✅ Ido found nothing worth your time in this PR."
        assert RECEIPT_RE.search(lines[-1]).group(1) == "0"  # type: ignore[union-attr]
        assert "Looks good to me" not in post["body"]
        check = next(c for c in gh.calls if c["op"] == "create_check_run")
        assert (check["conclusion"], check["output"]["title"]) == ("success", "Ido: no issues")

    def test_check_run_refused_review_still_posted(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _enable(monkeypatch)
        gh = FakeGitHubClient(
            pull=PULL, files=FILES, check_run_error=GitHubError(403, "Resource not accessible")
        )
        result = _run_single(db_session, gh)
        assert result.posted is True
        actions = list(db_session.scalars(select(AuditEvent.action)))
        assert "check_run_failed" in actions and "review_posted" in actions


class TestMulti:
    def test_receipt_and_neutral_check(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        _enable(monkeypatch)  # default policy: only critical fails
        result, gh = _run_multi(db_session, monkeypatch, _make_llm())
        assert result.posted
        post = next(c for c in gh.calls if c["op"] == "post_review")
        m = RECEIPT_RE.search(post["body"].splitlines()[-1])
        assert m and m.group(1) == "1" and m.group(2) == "fake-model"
        assert "| 🟠 Fix before merge | 🟠 1 high | 1 |" in post["body"]
        check = next(c for c in gh.calls if c["op"] == "create_check_run")
        assert (check["conclusion"], check["output"]["title"]) == (
            "neutral",
            "Ido: 1 issue (1 high)",
        )
