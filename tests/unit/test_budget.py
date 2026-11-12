"""BR-009 cost caps: BudgetGuard projections, recording, and the ledger."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from ido.db.models import LlmSpend, utcnow_naive
from ido.llm.budget import (
    BudgetedClient,
    BudgetExceeded,
    BudgetGuard,
    BudgetLimits,
    day_start,
    month_start,
    spend_report,
    spend_since,
)
from ido.llm.client import FakeLLM
from ido.llm.schema import LLMUsage, ReviewerOutput


def _limits(**kw) -> BudgetLimits:
    base = dict(
        usd_per_run=1.0,
        tokens_per_run=100_000,
        usd_per_day=5.0,
        usd_per_month=15.0,
        usd_per_installation_day=2.0,
        max_output_tokens=10,
    )
    base.update(kw)
    return BudgetLimits(**base)


def _spend(session, cost: float, *, when=None, installation_id=None) -> None:
    session.add(
        LlmSpend(
            created_at=when or utcnow_naive(),
            role="security",
            model="m",
            prompt_tokens=10,
            completion_tokens=5,
            cost_usd=cost,
            installation_id=installation_id,
        )
    )
    session.commit()


class TestGuard:
    def test_per_review_usd_cap_refuses_before_the_call(self) -> None:
        guard = BudgetGuard(limits=_limits(usd_per_run=0.05))
        fake = FakeLLM([{"findings": []}, {"findings": []}], cost_per_call=0.05)
        client = BudgetedClient(fake, guard, "logic")
        client.structured(system="s", user="u", schema=ReviewerOutput)
        with pytest.raises(BudgetExceeded) as exc:
            client.structured(system="s", user="u", schema=ReviewerOutput)
        assert exc.value.cap == "per_review_usd"
        assert len(fake.calls) == 1  # the refused call never reached the model
        assert guard.exceeded is exc.value

    def test_token_cap(self) -> None:
        guard = BudgetGuard(limits=_limits(tokens_per_run=155))
        client = BudgetedClient(FakeLLM([{"findings": []}] * 2), guard, "logic")
        client.structured(system="s", user="u", schema=ReviewerOutput)  # 150 tokens
        with pytest.raises(BudgetExceeded, match="per_review_tokens"):
            client.structured(system="s", user="u", schema=ReviewerOutput)

    def test_day_month_and_installation_caps_count_prior_spend(self, db_session) -> None:
        _spend(db_session, 14.99)  # this month, today
        guard = BudgetGuard.for_job(db_session, limits=_limits(usd_per_day=100))
        assert guard.prior_month_usd == pytest.approx(14.99)
        with pytest.raises(BudgetExceeded, match="per_month_usd"):
            guard.check("security", "unknown/model", "x" * 4000)

        _spend(db_session, 1.995, installation_id=7)
        g2 = BudgetGuard.for_job(
            db_session, installation_id=7, limits=_limits(usd_per_day=100, usd_per_month=100)
        )
        with pytest.raises(BudgetExceeded, match="per_installation_day_usd"):
            g2.check("security", "unknown/model", "x" * 4000)
        g3 = BudgetGuard.for_job(db_session, limits=_limits(usd_per_day=16.0, usd_per_month=100))
        with pytest.raises(BudgetExceeded, match="per_day_usd"):
            g3.check("security", "unknown/model", "x" * 4000)

    def test_preflight_refuses_when_month_already_spent(self, db_session) -> None:
        _spend(db_session, 15.0)
        guard = BudgetGuard.for_job(db_session, limits=_limits(usd_per_day=100))
        with pytest.raises(BudgetExceeded, match="per_month_usd"):
            guard.preflight()

    def test_old_spend_outside_windows_is_ignored(self, db_session) -> None:
        _spend(db_session, 50.0, when=month_start() - timedelta(days=1))
        assert spend_since(db_session, month_start()) == 0.0
        BudgetGuard.for_job(db_session, limits=_limits()).preflight()  # no raise

    def test_record_and_flush_writes_ledger_rows(self, db_session) -> None:
        guard = BudgetGuard(limits=_limits(), installation_id=3)
        guard.record(
            "security",
            LLMUsage(
                model="anthropic/claude-sonnet-5-5",
                prompt_tokens=1000,
                completion_tokens=200,
                total_tokens=1200,
                cost_usd=0.004,
                calls=1,
            ),
        )
        guard.record("triage", LLMUsage(model="h", cached=True))
        guard.flush(db_session)
        db_session.commit()
        rows = list(db_session.scalars(select(LlmSpend).order_by(LlmSpend.id)))
        assert [r.role for r in rows] == ["security", "triage"]
        assert rows[0].cost_usd == pytest.approx(0.004) and rows[0].installation_id == 3
        assert rows[1].cached is True and rows[1].cost_usd == 0.0
        summary = guard.summary()
        assert summary["cost_usd"] == pytest.approx(0.004)
        assert summary["by_role"]["security"]["tokens"] == 1200
        guard.flush(db_session)  # idempotent: nothing pending
        assert db_session.scalar(select(LlmSpend.id).where(LlmSpend.id > rows[1].id)) is None

    def test_spend_report(self, db_session) -> None:
        _spend(db_session, 0.25)
        report = spend_report(db_session)
        assert report["month"]["spent"] == pytest.approx(0.25)
        assert report["month"]["cap"] == 15.0  # default monthly cap
        assert report["today"]["remaining"] == pytest.approx(2.0 - 0.25)
        assert report["month_by_model_role"][0]["role"] == "security"


def test_day_and_month_start() -> None:
    now = utcnow_naive()
    assert day_start(now).hour == 0 and day_start(now).date() == now.date()
    assert month_start(now).day == 1
