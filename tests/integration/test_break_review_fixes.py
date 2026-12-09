"""Review of PR #47 (docs/BREAK_REPORT.md): the fixes of the red-team branch, broken again.

Every test here fails without its fix.
"""

from __future__ import annotations

import json

import pytest

from ido.db.models import Review, ReviewJob
from ido.github.fake import FakeGitHubClient
from ido.llm.client import LiteLLMClient
from ido.llm.router import ModelRouter
from tests.integration.test_break_reliability import FILES, PULL, _job


@pytest.fixture(autouse=True)
def _quiet(monkeypatch) -> None:
    monkeypatch.setenv("IDO_CONTEXT_SURROUNDING_LINES", "0")
    monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid: False)
    from ido.core.config import get_settings

    get_settings.cache_clear()


INVALID_FINDING = {
    "file_path": "src/app.py",
    "line_start": 2,
    "line_end": 2,
    "category": "not-a-category",  # every item invalid: a PR can prompt for this
    "severity": "high",
    "title": "Something bad",
    "description": "d",
    "evidence": ["import sys"],
    "confidence": 0.9,
}


def _real_salvage_client(answer_for) -> LiteLLMClient:
    """The REAL LiteLLMClient (salvage + re-ask) over litellm's mock_response: no network."""
    import litellm

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        return litellm.completion(**{**kwargs, "mock_response": json.dumps(answer_for(system))})

    return LiteLLMClient(
        model="openai/gpt-4o-mini", api_key="k", cache=False, completion=completion,
        sleep=lambda _s: None,
    )


def _answer(system: str) -> dict:
    if "TriageAgent" in system:
        return {"pr_type": "code", "run_specialists": ["correctness"]}
    if "VerifierAgent" in system:
        return {"verdicts": []}
    if "JudgeAgent" in system or "judge" in system.lower() and "Specialist" not in system:
        return {"summary": "judge", "decisions": []}
    return {"findings": [INVALID_FINDING, dict(INVALID_FINDING, line_start=3, line_end=3)]}


class TestEveryItemInvalid:
    @pytest.mark.parametrize("pipeline", ["single", "multi"])
    def test_is_incomplete_not_found_nothing_and_never_green(
        self, db_session, monkeypatch, pipeline
    ) -> None:
        from ido.core.config import get_settings
        from ido.review.jobs import run_review_job

        monkeypatch.setenv("IDO_CHECK_RUN_ENABLED", "true")
        monkeypatch.setenv("IDO_PIPELINE", pipeline)
        get_settings.cache_clear()
        job = _job(db_session)
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        client = _real_salvage_client(_answer)
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(client))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        run_review_job(str(job.id))

        db_session.expire_all()
        review = db_session.query(Review).filter(Review.review_job_id == job.id).one()
        assert review.models["degraded"] == "partial"
        assert "found nothing worth your time" not in review.summary
        assert "not a complete review" in review.summary
        (check,) = [c for c in gh.calls if c["op"] == "create_check_run"]
        assert check["conclusion"] == "failure"
        assert check["output"]["title"].startswith("Ido: review incomplete")
        assert db_session.get(ReviewJob, job.id).status == "succeeded"


def test_usage_counts_dropped_items() -> None:
    from ido.llm.schema import ReviewerOutput

    client = _real_salvage_client(lambda s: {"findings": [INVALID_FINDING]})
    parsed, usage = client.structured(system="s", user="u", schema=ReviewerOutput)
    assert parsed.findings == []
    assert usage.dropped_items == 1 and usage.repaired is True
