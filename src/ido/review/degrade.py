"""Graceful degradation when the LLM budget is spent (BR-009 cost constraint).

The spec's overflow rule ("fall back to Static Analysis Only, with a summary
notification on the PR") is reused for cost: once a cap is hit no further LLM
stage runs, the review keeps whatever deterministic results exist, and the PR
summary states plainly that AI review was skipped and why.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.llm.budget import BudgetExceeded, BudgetGuard
from ido.llm.schema import LLMUsage, ReviewerOutput
from ido.review.agents import AgentResult

ACTOR = "ido-worker"

_CAP_WORDS = {
    "per_review_usd": "the per-review cost cap",
    "per_review_tokens": "the per-review token cap",
    "per_day_usd": "today's cost cap",
    "per_month_usd": "this month's cost cap",
    "per_installation_day_usd": "today's cost cap for this installation",
}


def budget_note(exc: BudgetExceeded, *, stage: str) -> str:
    what = _CAP_WORDS.get(exc.cap, exc.cap)
    return (
        f"AI review stopped at the {stage} stage: {what} was reached. "
        "This review is degraded to static analysis only; findings below (if any) "
        "come from completed stages and deterministic checks."
    )


def empty_agent_result() -> AgentResult:
    return AgentResult(
        output=ReviewerOutput(), prompt_version="n/a", usage=LLMUsage(model="none (budget)")
    )


def record_budget_stop(
    session: Session, *, job_id: uuid.UUID, exc: BudgetExceeded, stage: str
) -> None:
    audit(
        session,
        actor=ACTOR,
        action="budget_exceeded",
        entity_type="review_job",
        entity_id=job_id,
        job_id=job_id,
        payload={"cap": exc.cap, "detail": exc.detail, "stage": stage, "degraded": "static_only"},
    )


def usage_with_budget(usage: dict, guard: BudgetGuard | None) -> dict:
    """job.usage: token usage + (when budgeted) USD cost and cap state."""
    out = dict(usage)
    if guard is not None:
        out["budget"] = guard.summary()
        out["cost_usd"] = guard.summary()["cost_usd"]
    return out
