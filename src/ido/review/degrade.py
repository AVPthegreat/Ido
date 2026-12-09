"""Graceful degradation to "static analysis only".

Three triggers share one rule, the spec's overflow behaviour ("fall back to
Static Analysis Only, with a summary notification on the PR"):

- the LLM budget is spent (BR-009 cost constraint, `BudgetExceeded`);
- the LLM is unavailable after retries and the fallback model (spec TEST-010
  "LLM API unavailable: graceful degradation, static findings still posted",
  `LLMError`);
- the diff is over the full-review limit (spec "Diff Ingestion Limits &
  Guardrails": 1,000 lines or 20 files).

No further LLM stage runs after a stop, the review keeps whatever
deterministic results exist (Semgrep/CodeQL findings and completed stages),
and the PR summary states plainly that AI review was skipped and why. The
public note never carries the internal error text; that goes to the audit
trail only.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.llm.budget import BudgetExceeded, BudgetGuard
from ido.llm.client import LLMError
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


def llm_down_note(*, stage: str) -> str:
    return (
        f"AI review stopped at the {stage} stage: the language model was unavailable "
        "(retries and the fallback model failed). This review is degraded to static "
        "analysis only; findings below (if any) come from completed stages and "
        "deterministic checks."
    )


def stop_note(exc: BudgetExceeded | LLMError, *, stage: str) -> str:
    """The public PR note for a budget stop or an LLM outage."""
    if isinstance(exc, BudgetExceeded):
        return budget_note(exc, stage=stage)
    return llm_down_note(stage=stage)


def contract_loss_note(usages: list[LLMUsage | None]) -> str:
    """The note when a model answer broke the output contract and salvage dropped
    items (``usage.dropped_items``) or nothing could be kept (``usage.degraded``).

    The review is INCOMPLETE then: an answer whose every finding is invalid
    salvages to an empty, valid object, and a PR can prompt for that. It must
    never read as "found nothing" or turn the Ido check green (review of PR #47).
    Starts with "Partial" so the review is stored as degraded="partial".
    """
    real = [u for u in usages if u is not None]
    lost = sum(u.dropped_items for u in real)
    if not lost and not any(u.degraded for u in real):
        return ""
    what = (
        f"{lost} item(s) of its answer were invalid and dropped"
        if lost
        else ("its answer could not be used")
    )
    return (
        "Partial AI review: the language model broke the output contract and "
        f"{what}. Findings below (if any) are what could be kept; this is not a "
        "complete review."
    )


def oversize_note(*, lines: int, files: int, max_lines: int, max_files: int) -> str:
    return (
        f"This PR changes {lines} line(s) in {files} file(s), over the full-review limit "
        f"({max_lines} lines or {max_files} files). The multi-agent AI review was skipped; "
        "this review is static analysis only."
    )


def is_oversized(
    files: list, *, path_allowed: Callable[[str], bool], max_lines: int, max_files: int
) -> tuple[bool, int, int]:
    """(over the limit?, changed lines, files) over the reviewable FileDiffs.

    Lockfiles, vendored/generated files and paths excluded by .ido.yml do not
    count: a PR that only bumps package-lock.json is not "too large".
    """
    from ido.review.context import _skippable
    from ido.review.diffmodel import total_changed_lines

    reviewable = [f for f in files if _skippable(f.new_path) is None and path_allowed(f.new_path)]
    lines = total_changed_lines(reviewable)
    return (lines > max_lines or len(reviewable) > max_files), lines, len(reviewable)


def static_only_note() -> str:
    return (
        "Static-analysis-only mode is on for this deployment (IDO_STATIC_ONLY): no AI "
        "agents ran. Findings below come from Semgrep/CodeQL only."
    )


def empty_agent_result(reason: str = "budget") -> AgentResult:
    return AgentResult(
        output=ReviewerOutput(), prompt_version="n/a", usage=LLMUsage(model=f"none ({reason})")
    )


def record_llm_failure(session: Session, *, job_id: uuid.UUID, exc: LLMError, stage: str) -> None:
    audit(
        session,
        actor=ACTOR,
        action="llm_unavailable",
        entity_type="review_job",
        entity_id=job_id,
        job_id=job_id,
        payload={
            "code": "LLM_UNAVAILABLE",
            "stage": stage,
            "error": str(exc)[:500],
            "degraded": "static_only",
        },
    )


def record_stop(
    session: Session, *, job_id: uuid.UUID, exc: BudgetExceeded | LLMError, stage: str
) -> None:
    if isinstance(exc, BudgetExceeded):
        record_budget_stop(session, job_id=job_id, exc=exc, stage=stage)
    else:
        record_llm_failure(session, job_id=job_id, exc=exc, stage=stage)


def record_oversize(
    session: Session, *, job_id: uuid.UUID, lines: int, files: int, max_lines: int, max_files: int
) -> None:
    audit(
        session,
        actor=ACTOR,
        action="diff_oversized",
        entity_type="review_job",
        entity_id=job_id,
        job_id=job_id,
        payload={
            "changed_lines": lines,
            "files": files,
            "max_lines": max_lines,
            "max_files": max_files,
            "degraded": "static_only",
        },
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


def llm_skip_reason(
    session: Session,
    *,
    job_id: uuid.UUID,
    files: list,
    path_allowed: Callable[[str], bool],
    static_only: bool,
    max_lines: int,
    max_files: int,
) -> str:
    """Decide before any LLM call whether the agents run at all.

    Returns the public PR note ("" = run the agents) and writes the audit
    event when they do not.
    """
    if static_only:
        audit(
            session,
            actor=ACTOR,
            action="static_only_mode",
            entity_type="review_job",
            entity_id=job_id,
            job_id=job_id,
            payload={"degraded": "static_only", "reason": "IDO_STATIC_ONLY"},
        )
        return static_only_note()
    over, lines, n_files = is_oversized(
        files, path_allowed=path_allowed, max_lines=max_lines, max_files=max_files
    )
    if over:
        record_oversize(
            session,
            job_id=job_id,
            lines=lines,
            files=n_files,
            max_lines=max_lines,
            max_files=max_files,
        )
        return oversize_note(lines=lines, files=n_files, max_lines=max_lines, max_files=max_files)
    return ""
