"""The Trust page (GET /api/v1/stats/trust): Ido's own numbers, honestly.

Four blocks for the last N UTC days (today included, like /stats/overview),
each computed only from rows Ido already stores. docs/trust.md has every
definition with its exact query; in short:

1. findings: findings posted inline (`comment_id` set) on posted reviews
   created in the window (the same set as /stats/acceptance). Of the serious
   ones (critical, high) the proof outcome from `findings.proof_status`:
   proven, not proven, error, skipped (by the reason the proof stage
   recorded: sandbox unavailable, budget, no runner for the language,
   other), stopped by the review's time budget, or never attempted. Proof
   precision uses human verdicts only (the resolution workflow): proven
   findings a human marked RESOLVED over proven findings with any human
   verdict (RESOLVED, DISMISSED, FALSE_POSITIVE). Strict on purpose: a
   dismissed proven finding counts against it.
2. silence: pull requests with a posted review in the window; "silent" ones
   got zero inline comments in the window (a review can still list findings
   in its summary only). "Nothing found" reviews: posted reviews whose run
   stored no finding that passed the gate (`findings.gate_status = passed`),
   so the summary is the one-line verdict plus the receipt. Incomplete
   reviews (`models.degraded` set: the model was down, the budget ran out,
   items were dropped) are their own number and are never counted as
   "nothing found" or as silent.
3. cost and speed: model spend attributed to review jobs exactly like
   /stats/spend (one review = one job's calls in the window). Time to first
   comment: per pull request reviewed in the window, its first
   `review_posted` audit event (all time, one GROUP BY in SQL) when that falls
   in the window, minus the enqueue time of the job that posted it (queueing
   that job, not the PR opening). Nothing else is measured; a value with no
   rows is null.
4. money/data guard: per pull request, the level the guard stored on its
   latest posted review in the window that carries one
   (`reviews.models.money_risk.level`; absent when the guard was off; a level
   this page does not know is counted as `other`). That is the rule-graded
   level; the summary line can be raised by the money specialist's posted
   findings, which is not stored separately.

Only the two JSON fields used (money level, budget-stopped proof keys) are
read from `reviews.models`; alembic trust_0001 indexes reviews on
(status, created_at) for the window scan.

Tenant isolation: the repositories of `spend._visible_repos` (a key limited
to some repositories sees only those; a student sees no class-wide numbers).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.api.v1.auth import Principal
from ido.api.v1.overview import _pct
from ido.api.v1.spend import _attributed, _r, _visible_repos
from ido.api.v1.views import chunks
from ido.db.models import (
    AuditEvent,
    Finding,
    GateStatus,
    LlmSpend,
    PullRequest,
    Review,
    ReviewJob,
    ReviewStatus,
    utcnow_naive,
)
from ido.db.models_human import FindingState
from ido.llm.budget import day_start
from ido.outcomes import HUMAN_OUTCOME

MAX_DAYS = 365
SERIOUS = ("critical", "high")
RISK_LEVELS = ("high", "incomplete", "low", "none", "other")
SKIP_REASONS = ("sandbox_unavailable", "budget", "no_runner", "other")


def skip_reason(reason: str | None) -> str:
    """Group the proof stage's skip reasons (ido.proof.stage) for the page."""
    text = (reason or "").lower()
    if text.startswith("sandbox unavailable"):
        return "sandbox_unavailable"
    if "cap" in text:  # per-review attempt cap, per-review cost cap, a budget cap
        return "budget"
    if text.startswith("no proof runner"):
        return "no_runner"
    return "other"


def _naive(at: datetime) -> datetime:
    if at.tzinfo is not None:
        return at.replace(tzinfo=None) - (at.utcoffset() or timedelta(0))
    return at


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def trust_overview(session: Session, principal: Principal, *, days: int = 30) -> dict:
    days = max(1, min(MAX_DAYS, days))
    now = utcnow_naive()
    window_start = day_start(now) - timedelta(days=days - 1)
    repos = _visible_repos(session, principal)
    repo_ids = list(repos)
    scoped = principal.allowed_repositories is not None

    by_severity: dict[str, int] = defaultdict(int)
    proof: dict[str, int] = {
        "serious": 0,
        "proven": 0,
        "not_proven": 0,
        "error": 0,
        "skipped": 0,
        "time_budget_stopped": 0,
        "not_attempted": 0,
    }
    skipped_by: dict[str, int] = {k: 0 for k in SKIP_REASONS}
    verdicts = {"accepted": 0, "dismissed": 0, "rejected": 0}
    posted_reviews = 0
    nothing_found = 0
    incomplete_reviews = 0
    reviewed_prs: set[int] = set()
    complete_prs: set[int] = set()  # PRs with at least one complete (not degraded) review
    commented_prs: set[int] = set()
    review_costs: list[float] = []
    first_comment_minutes: list[float] = []
    money_latest: dict[int, tuple[datetime, int, str]] = {}

    if repo_ids:
        in_scope = (
            PullRequest.repository_id.in_(repo_ids),
            Review.status == ReviewStatus.posted.value,
            Review.created_at >= window_start,
        )

        # --- posted reviews in the window: silence, money level, time-budget stops.
        # Only the JSON fields used are selected, never the whole `models` blob.
        # `degraded` ("partial" | "static_only", pipeline.py) marks a review that did
        # not fully run: it is counted as incomplete, never as "nothing found" or silent.
        level_col = Review.models[("money_risk", "level")].as_string()
        stopped_col = Review.models[("proof", "budget_stopped_keys")]
        degraded_col = Review.models["degraded"].as_string()
        stopped_keys: set[str] = set()
        for review_id, pr_id, created, level, stopped, degraded in session.execute(
            select(
                Review.id,
                Review.pull_request_id,
                Review.created_at,
                level_col,
                stopped_col,
                degraded_col,
            )
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .where(*in_scope)
        ).all():
            posted_reviews += 1
            reviewed_prs.add(int(pr_id))
            if degraded:
                incomplete_reviews += 1
            else:
                complete_prs.add(int(pr_id))
            if isinstance(stopped, list):
                stopped_keys.update(str(k) for k in stopped)
            if level is not None:  # None: the guard did not run on this review
                prev = money_latest.get(int(pr_id))
                if prev is None or (created, int(review_id)) > (prev[0], prev[1]):
                    money_latest[int(pr_id)] = (created, int(review_id), str(level))

        # silence: PRs that got an inline comment
        for (pr_id,) in session.execute(
            select(Review.pull_request_id)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .join(Finding, Finding.review_id == Review.id)
            .where(*in_scope, Finding.comment_id.is_not(None))
            .distinct()
        ).all():
            commented_prs.add(int(pr_id))
        # "nothing found": a complete run that stored no finding that passed the gate
        found_reviews = int(
            session.scalar(
                select(func.count(func.distinct(Review.id)))
                .join(PullRequest, PullRequest.id == Review.pull_request_id)
                .join(Finding, Finding.review_id == Review.id)
                .where(
                    *in_scope,
                    Finding.gate_status == GateStatus.passed.value,
                    func.coalesce(degraded_col, "") == "",
                )
            )
            or 0
        )
        nothing_found = posted_reviews - incomplete_reviews - found_reviews

        # --- findings posted, by severity and proof outcome, with human verdicts
        reason = Finding.proof["reason"].as_string()

        def posted_findings(*cols: Any) -> Any:
            return (
                select(*cols)
                .join(Review, Review.id == Finding.review_id)
                .join(PullRequest, PullRequest.id == Review.pull_request_id)
                .where(*in_scope, Finding.comment_id.is_not(None))
            )

        for sev, status, why, human, n in session.execute(
            posted_findings(
                Finding.severity,
                Finding.proof_status,
                reason,
                FindingState.status,
                func.count(Finding.id),
            )
            .outerjoin(FindingState, FindingState.finding_id == Finding.id)
            .group_by(Finding.severity, Finding.proof_status, reason, FindingState.status)
        ).all():
            n = int(n)
            by_severity[str(sev)] += n
            if sev not in SERIOUS:
                continue
            proof["serious"] += n
            if status in ("proven", "not_proven", "error", "skipped"):
                proof[status] += n
                if status == "skipped":
                    skipped_by[skip_reason(why)] += n
                if status == "proven" and human in HUMAN_OUTCOME:
                    verdicts[HUMAN_OUTCOME[human]] += n
            else:
                proof["not_attempted"] += n
        # of the never-attempted ones, those the review's time budget stopped
        keys = sorted(stopped_keys)
        for part in chunks(keys):
            stopped = int(
                session.scalar(
                    posted_findings(func.count(Finding.id)).where(
                        Finding.external_key.in_(part),
                        Finding.proof_status.is_(None),
                        Finding.severity.in_(SERIOUS),
                    )
                )
                or 0
            )
            proof["time_budget_stopped"] += stopped
            proof["not_attempted"] -= stopped

        # --- cost per AI review (job), attributed like /stats/spend
        for _job, cost in session.execute(
            _attributed(
                "review",
                LlmSpend.review_job_id,
                func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
            )
            .where(
                LlmSpend.created_at >= window_start,
                PullRequest.repository_id.in_(repo_ids),
            )
            .group_by(LlmSpend.review_job_id)
        ).all():
            review_costs.append(float(cost))

        # --- time to first comment, in SQL: per PR reviewed in the window, its first
        # review_posted event (all time) if that falls in the window. Bounded by the
        # PRs with a posted review in the window, never the whole audit log.
        window_prs = (
            select(Review.pull_request_id)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .where(*in_scope)
            .distinct()
        )
        firsts = (
            select(
                ReviewJob.pull_request_id.label("pr_id"),
                func.min(AuditEvent.occurred_at).label("first_at"),
            )
            .join(ReviewJob, ReviewJob.id == AuditEvent.job_id)
            .where(
                AuditEvent.action == "review_posted",
                ReviewJob.pull_request_id.in_(window_prs),
            )
            .group_by(ReviewJob.pull_request_id)
            .having(func.min(AuditEvent.occurred_at) >= window_start)
            .subquery()
        )
        first: dict[int, tuple[datetime, datetime]] = {}
        for pr_id, posted_at, enqueued in session.execute(
            select(firsts.c.pr_id, firsts.c.first_at, ReviewJob.enqueued_at)
            .join(ReviewJob, ReviewJob.pull_request_id == firsts.c.pr_id)
            .join(
                AuditEvent,
                (AuditEvent.job_id == ReviewJob.id)
                & (AuditEvent.action == "review_posted")
                & (AuditEvent.occurred_at == firsts.c.first_at),
            )
        ).all():
            if posted_at is None or enqueued is None:
                continue
            posted_at, enqueued = _naive(posted_at), _naive(enqueued)
            first.setdefault(int(pr_id), (posted_at, enqueued))  # one row per PR
        for posted_at, enqueued in first.values():
            first_comment_minutes.append(max(0.0, (posted_at - enqueued).total_seconds() / 60.0))

    decided = sum(verdicts.values())
    reviewed = len(reviewed_prs)
    # silence: only PRs with a complete review; a PR whose reviews all degraded is
    # not "silent", Ido never fully looked at it
    silence_reviewed = len(complete_prs)
    silent = silence_reviewed - len(commented_prs & complete_prs)
    money_counts = {k: 0 for k in RISK_LEVELS}
    for _at, _rid, lvl in money_latest.values():
        money_counts[lvl if lvl in money_counts else "other"] += 1
    n_cost = len(review_costs)
    return {
        "scope": "repositories" if scoped else "all",
        "days": days,
        "window_start_utc": window_start.date().isoformat(),
        "generated_at_utc": now.replace(microsecond=0).isoformat() + "Z",
        "findings": {
            "posted": sum(by_severity.values()),
            "by_severity": dict(by_severity),
            "proof": {
                **proof,
                "skipped_by_reason": skipped_by,
                "human_verdicts": {**verdicts, "decided": decided},
                "precision": _share(verdicts["accepted"], decided),
            },
        },
        "silence": {
            "reviewed_pull_requests": silence_reviewed,
            "silent_pull_requests": silent,
            "silent_share": _share(silent, silence_reviewed),
            "posted_reviews": posted_reviews,
            "nothing_found_reviews": nothing_found,
            "incomplete_reviews": incomplete_reviews,
        },
        "cost": {
            "ai_reviews": n_cost,
            "total_usd": _r(sum(review_costs)),
            "median_usd": _r(median(review_costs)) if n_cost else None,
            "time_to_first_comment": {
                "count": len(first_comment_minutes),
                "p50_minutes": _pct(first_comment_minutes, 0.5),
                "p90_minutes": _pct(first_comment_minutes, 0.9),
            },
        },
        "money_guard": {
            "reviewed_pull_requests": reviewed,
            "checked_pull_requests": len(money_latest),
            "by_level": money_counts,
        },
    }
