""".ido.yml skip_categories, end to end: a turned-off category is never posted
(single and multi), its specialist is never run (multi), and the PR summary says
which categories are off."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, GateCheck
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.repo_config import parse_repo_config
from tests.integration.test_multi_pipeline import _make_llm
from tests.integration.test_pipeline_flow import FILES, LLM_RESPONSE, PULL, _seed


def _single(db_session, cfg_text: str):
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    gh = FakeGitHubClient(pull=PULL, files=FILES)
    run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=FakeLLM([LLM_RESPONSE]),
        github=gh,
        repo_config=parse_repo_config(cfg_text),
    )
    return next(c for c in gh.calls if c["op"] == "post_review")


class TestSkipCategories:
    def test_single_turned_off_category_is_stored_not_posted(self, db_session) -> None:
        post = _single(db_session, "skip_categories: [correctness]\n")

        assert post["comments"] == []
        assert "Turned off for this repository in `.ido.yml`: correctness." in post["body"]
        good = db_session.scalar(
            select(Finding).where(Finding.title == "Retry loop runs MAX_RETRIES + 1 times")
        )
        assert good.gate_status == "rejected"
        assert "turned off in .ido.yml" in good.gate_reason["rejection"]
        check = db_session.scalar(
            select(GateCheck).where(
                GateCheck.finding_id == good.id, GateCheck.check_name == "repo_category_off"
            )
        )
        assert check is not None and check.detail == {"category": "correctness"}
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "repo_categories_filtered" in actions

    def test_single_other_categories_unaffected(self, db_session) -> None:
        post = _single(db_session, "skip_categories: [style, tests]\n")
        assert len(post["comments"]) == 1
        assert "Turned off for this repository in `.ido.yml`: tests, style." in post["body"]

    def test_no_config_no_note(self, db_session) -> None:
        post = _single(db_session, "")
        assert len(post["comments"]) == 1
        assert ".ido.yml" not in post["body"]

    def test_multi_does_not_run_the_turned_off_specialist(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("IDO_PIPELINE", "multi")
        from ido.core.config import get_settings
        from ido.review.pipeline import run_pipeline

        get_settings.cache_clear()
        job, pr, repo = _seed(db_session)
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        llm = _make_llm()
        run_pipeline(
            db_session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=llm,
            github=gh,
            repo_config=parse_repo_config("skip_categories: [security]\n"),
        )

        systems = [c["system"] for c in llm.calls]
        assert not any("Ido's security specialist" in s for s in systems)
        assert any("Ido's correctness specialist" in s for s in systems)
        post = next(c for c in gh.calls if c["op"] == "post_review")
        assert len(post["comments"]) == 1  # the correctness finding still posts
        triage = db_session.scalar(
            select(AuditEvent).where(AuditEvent.action == "triage_completed")
        )
        assert "security" not in triage.payload["specialists"]
