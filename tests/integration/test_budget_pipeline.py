"""Cost caps end to end: degrade to static-only, record spend, fail fast on config."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.core.errors import ConfigurationError
from ido.db.models import AuditEvent, JobStatus, LlmSpend, Review, ReviewJob, utcnow_naive
from ido.github.fake import FakeGitHubClient
from ido.llm.budget import BudgetGuard, BudgetLimits, budget_router
from ido.llm.client import FakeLLM
from ido.llm.router import ModelRouter
from tests.integration.test_pipeline_flow import FILES, LLM_RESPONSE, PULL, _seed


def _limits(**kw) -> BudgetLimits:
    base = dict(
        usd_per_run=1.0,
        tokens_per_run=1_000_000,
        usd_per_day=100.0,
        usd_per_month=15.0,
        usd_per_installation_day=100.0,
        max_output_tokens=10,
    )
    base.update(kw)
    return BudgetLimits(**base)


def _run(db_session, llm: FakeLLM, guard: BudgetGuard, *, post: bool = True):
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    guard.review_job_id = job.id
    router = budget_router(ModelRouter.single(llm), guard)
    gh = FakeGitHubClient(pull=PULL, files=FILES)
    result = run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=router.default,
        github=gh,
        router=router,
        budget=guard,
        post=post,
    )
    db_session.commit()
    return result, gh, job


class TestDegradeToStaticOnly:
    def test_month_cap_spent_means_no_llm_call_and_a_pr_note(self, db_session) -> None:
        db_session.add(LlmSpend(created_at=utcnow_naive(), role="x", model="m", cost_usd=15.0))
        db_session.commit()
        llm = FakeLLM([LLM_RESPONSE])
        guard = BudgetGuard.for_job(db_session, limits=_limits())
        result, gh, job = _run(db_session, llm, guard)

        assert llm.calls == []  # not one paid call once the month is spent
        review = db_session.get(Review, result.review_id)
        assert review.models["degraded"] == "static_only"
        assert "this month's cost cap" in review.summary
        assert "static analysis only" in review.summary
        post = next(c for c in gh.calls if c["op"] == "post_review")
        assert "static analysis only" in post["body"]
        assert post["comments"] == []
        stop = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "budget_exceeded"))
        assert stop.payload["cap"] == "per_month_usd" and stop.payload["stage"] == "reviewer"

    def test_multi_stops_after_triage_and_says_so(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.core.config import get_settings
        from tests.integration.test_multi_pipeline import _make_llm

        monkeypatch.setenv("IDO_PIPELINE", "multi")
        get_settings.cache_clear()
        llm = _make_llm()
        llm.cost_per_call = 0.999  # triage alone spends ~all of the $1 per-review cap
        guard = BudgetGuard(limits=_limits(usd_per_run=1.0))
        result, gh, job = _run(db_session, llm, guard)

        assert len(llm.calls) == 1 and "TriageAgent" in llm.calls[0]["system"]
        review = db_session.get(Review, result.review_id)
        assert review.models["degraded"] == "static_only"
        assert review.models["budget"]["exceeded"]["cap"] == "per_review_usd"
        assert "specialist stage" in review.summary
        assert result.stored_findings == 0
        spend = list(db_session.scalars(select(LlmSpend)))
        assert len(spend) == 1 and spend[0].role == "triage"
        assert spend[0].cost_usd == pytest.approx(0.999)
        assert job.usage["cost_usd"] == pytest.approx(0.999)

    def test_within_budget_records_every_call(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.core.config import get_settings
        from tests.integration.test_multi_pipeline import _make_llm

        monkeypatch.setenv("IDO_PIPELINE", "multi")
        get_settings.cache_clear()
        llm = _make_llm()
        llm.cost_per_call = 0.01
        guard = BudgetGuard(limits=_limits())
        result, gh, job = _run(db_session, llm, guard)
        review = db_session.get(Review, result.review_id)
        assert review.models["degraded"] is None
        roles = sorted(r.role for r in db_session.scalars(select(LlmSpend)))
        # triage, 2 specialists (correctness->logic, security->security), verifier, judge
        assert roles == ["judge", "logic", "security", "triage", "verifier"]
        assert job.usage["cost_usd"] == pytest.approx(0.05)
        assert review.models["routing"]["security"] == "fake-model"


class TestJobRunner:
    def test_job_records_spend_and_cost(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        job, pr, repo = _seed(db_session)
        fake = FakeLLM([LLM_RESPONSE], cost_per_call=0.02)
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(fake))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda session, repository: gh)
        from ido.review.jobs import run_review_job

        run_review_job(str(job.id))
        db_session.expire_all()
        job = db_session.get(ReviewJob, job.id)
        assert job.status == JobStatus.succeeded.value
        assert job.usage["cost_usd"] == pytest.approx(0.02)
        row = db_session.scalar(select(LlmSpend))
        assert row.review_job_id == job.id and row.installation_id == repo.installation_id

    def test_config_error_marks_dead_without_retry(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job, pr, repo = _seed(db_session)
        gh = FakeGitHubClient(pull=PULL, files=FILES)

        def no_key():
            raise ConfigurationError("IDO_LLM_API_KEY is not set")

        monkeypatch.setattr("ido.review.jobs.build_router", no_key)
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda session, repository: gh)
        from ido.review.jobs import run_review_job

        run_review_job(str(job.id))  # does not raise -> RQ will not retry
        db_session.expire_all()
        job = db_session.get(ReviewJob, job.id)
        assert job.status == JobStatus.dead.value
        assert "IDO_LLM_API_KEY" in job.error
        actions = list(db_session.scalars(select(AuditEvent.action)))
        assert "job_config_error" in actions
