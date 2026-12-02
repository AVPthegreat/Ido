"""Acceptance for the dashboard (GET /api/v1/stats/acceptance).

What a team lead (or a buyer) asks of a reviewer bot: of the comments it
posted, how many did developers act on? Every finding Ido posted inline gets
one outcome (rules in `ido.outcomes`): accepted, fixed, dismissed, rejected,
ignored or open.

  acceptance_rate = (accepted + fixed) / (findings that are no longer open)
  dismissal_rate  = (dismissed + rejected) / (findings that are no longer open)

Open findings are left out of both rates (nobody has acted yet); `ignored`
counts against acceptance (the PR was merged or closed with the comment
unanswered). Rates are null while nothing is decided.

The window is by the day a finding was posted (its review's UTC day): "of
what Ido posted in the last N days, what happened to it". Breakdowns: per
repository, category, severity and agent (the spec's security / logic /
quality agents, or the static tool for a Semgrep or CodeQL finding).

Cost: two SQL queries per request, both bounded: a GROUP BY over (repository,
category, severity, static provenance, source, outcome) for every count, and the 20 latest decided
findings with ORDER BY + LIMIT. No finding row is loaded into Python.

Tenant isolation: exactly like /stats/spend, a key limited to some
repositories sees only those repositories' findings and reasons.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy import case, func, literal, select
from sqlalchemy.orm import Session

from ido.api.v1.auth import Principal
from ido.api.v1.spend import _day, _visible_repos
from ido.api.v1.views import AGENT_TYPE_BY_CATEGORY, _tool_name
from ido.db.models import Finding, PullRequest, Review, ReviewStatus, utcnow_naive
from ido.db.models_human import FindingState, Resolution
from ido.db.models_outcomes import FindingOutcome
from ido.outcomes import HUMAN_OUTCOME, OUTCOMES

MAX_DAYS = 365
RECENT = 20
MAX_PULL_REQUESTS = 50
_DECIDED = ("accepted", "fixed", "dismissed", "rejected", "ignored")
_HUMAN = tuple(HUMAN_OUTCOME)

# The same precedence as ido.outcomes.effective_outcome, in SQL.
OUTCOME_SQL = case(
    *[(FindingState.status == status, literal(name)) for status, name in HUMAN_OUTCOME.items()],
    (FindingOutcome.outcome.in_(("fixed", "ignored")), FindingOutcome.outcome),
    else_=literal("open"),
)
# The two evidence fragments views._tool_name reads (provenance.static and
# source), grouped as they are and passed to _tool_name itself, so the agent
# label here can never disagree with the finding's provenance elsewhere.
STATIC_SQL = Finding.evidence[("provenance", "static")]
SOURCE_SQL = Finding.evidence[("source",)]
DECIDED_AT_SQL = case(
    (FindingState.status.in_(_HUMAN), FindingState.updated_at),
    else_=FindingOutcome.updated_at,
)


def agent_of(category: str, static: Any, source: Any) -> str:
    """The static tool name exactly as views._tool_name reads it ("semgrep",
    "codeql", or "static" for an unnamed tool), else the spec's agent type for
    the category (security, logic, quality)."""
    evidence: dict[str, Any] = {}
    if static is not None:
        evidence["provenance"] = {"static": static}
    if source is not None:
        evidence["source"] = source
    tool = _tool_name(cast(Finding, SimpleNamespace(evidence=evidence)))
    return tool or AGENT_TYPE_BY_CATEGORY.get(category, "logic")


def _empty() -> dict[str, int]:
    return {k: 0 for k in ("posted", *OUTCOMES)}


def _with_rates(counts: dict[str, int]) -> dict[str, Any]:
    decided = sum(counts[k] for k in _DECIDED)
    return {
        **counts,
        "decided": decided,
        "acceptance_rate": round((counts["accepted"] + counts["fixed"]) / decided, 3)
        if decided
        else None,
        "dismissal_rate": round((counts["dismissed"] + counts["rejected"]) / decided, 3)
        if decided
        else None,
    }


def _breakdown(groups: dict[str, dict[str, int]], key: str) -> list[dict[str, Any]]:
    return sorted(
        ({key: k, **_with_rates(v)} for k, v in groups.items()),
        key=lambda r: (-r["posted"], str(r[key])),
    )


def _iso(at: Any, default: Any) -> str:
    at = at or default
    if getattr(at, "tzinfo", None) is not None:
        at = at.replace(tzinfo=None) - (at.utcoffset() or timedelta(0))
    return str(at.replace(microsecond=0).isoformat()) + "Z"


def _ts(at: Any) -> float:
    return at.timestamp() if at is not None else 0.0


def acceptance_overview(session: Session, principal: Principal, *, days: int = 30) -> dict:
    days = max(1, min(MAX_DAYS, days))
    now = utcnow_naive()
    window_start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    repos = _visible_repos(session, principal)
    repo_ids = list(repos)
    scoped = principal.allowed_repositories is not None

    totals = _empty()
    per_repo: dict[int, dict[str, int]] = defaultdict(_empty)
    per_cat: dict[str, dict[str, int]] = defaultdict(_empty)
    per_sev: dict[str, dict[str, int]] = defaultdict(_empty)
    per_agent: dict[str, dict[str, int]] = defaultdict(_empty)
    recent: list[dict[str, Any]] = []
    per_day: dict[str, dict[str, int]] = defaultdict(_empty)
    per_pr: dict[int, dict[str, int]] = defaultdict(_empty)
    pr_last: dict[int, Any] = {}
    pr_rows: list[dict[str, Any]] = []
    first_posted: Any = None

    if repo_ids:

        def posted_in_window(*cols: Any) -> Any:
            return (
                select(*cols)
                .join(Review, Review.id == Finding.review_id)
                .join(PullRequest, PullRequest.id == Review.pull_request_id)
                .outerjoin(FindingState, FindingState.finding_id == Finding.id)
                .outerjoin(FindingOutcome, FindingOutcome.finding_id == Finding.id)
                .where(
                    PullRequest.repository_id.in_(repo_ids),
                    Review.status == ReviewStatus.posted.value,
                    Finding.comment_id.is_not(None),
                    Review.created_at >= window_start,
                )
            )

        outcome = OUTCOME_SQL.label("outcome")
        static = STATIC_SQL.label("static")
        source = SOURCE_SQL.label("source")
        for repo_id, category, severity, static_v, source_v, out, n in session.execute(
            posted_in_window(
                PullRequest.repository_id,
                Finding.category,
                Finding.severity,
                static,
                source,
                outcome,
                func.count(Finding.id),
            ).group_by(
                PullRequest.repository_id,
                Finding.category,
                Finding.severity,
                static,
                source,
                outcome,
            )
        ).all():
            agent = agent_of(category, static_v, source_v)
            for bucket in (
                totals,
                per_repo[int(repo_id)],
                per_cat[category],
                per_sev[severity],
                per_agent[agent],
            ):
                bucket["posted"] += int(n)
                bucket[str(out)] += int(n)

        # per UTC posted day, and per pull request
        day_col = func.date(Review.created_at)
        for day, out, n in session.execute(
            posted_in_window(day_col, outcome, func.count(Finding.id)).group_by(day_col, outcome)
        ).all():
            bucket = per_day[_day(day)]
            bucket["posted"] += int(n)
            bucket[str(out)] += int(n)
        for pr_id, out, n, last in session.execute(
            posted_in_window(
                PullRequest.id, outcome, func.count(Finding.id), func.max(Review.created_at)
            ).group_by(PullRequest.id, outcome)
        ).all():
            bucket = per_pr[int(pr_id)]
            bucket["posted"] += int(n)
            bucket[str(out)] += int(n)
            if last is not None and (pr_last.get(int(pr_id)) is None or last > pr_last[int(pr_id)]):
                pr_last[int(pr_id)] = last
        top = sorted(
            per_pr,
            key=lambda p: (-per_pr[p]["posted"], -_ts(pr_last.get(p)), -p),
        )[:MAX_PULL_REQUESTS]
        if top:
            prs = {
                p.id: p for p in session.scalars(select(PullRequest).where(PullRequest.id.in_(top)))
            }
            for pid in top:
                pr = prs[pid]
                pr_rows.append(
                    {
                        "pull_request_id": pr.id,
                        "number": pr.number,
                        "title": pr.title or f"Pull request #{pr.number}",
                        "repository": repos.get(pr.repository_id, f"#{pr.repository_id}"),
                        "last_posted_at": _iso(pr_last.get(pid), now) if pid in pr_last else None,
                        **_with_rates(per_pr[pid]),
                    }
                )
        # the first posted finding ever (all time), in the visible repositories
        first_posted = session.scalar(
            select(func.min(Review.created_at))
            .join(Finding, Finding.review_id == Review.id)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .where(
                PullRequest.repository_id.in_(repo_ids),
                Review.status == ReviewStatus.posted.value,
                Finding.comment_id.is_not(None),
            )
        )

        decided_at = DECIDED_AT_SQL.label("decided_at")
        for (
            key,
            title,
            category,
            severity,
            repo_id,
            number,
            out,
            at,
            observed_reason,
            human_reason,
            human_by,
        ) in session.execute(
            posted_in_window(
                Finding.external_key,
                Finding.title,
                Finding.category,
                Finding.severity,
                PullRequest.repository_id,
                PullRequest.number,
                outcome,
                decided_at,
                FindingOutcome.reason,
                Resolution.reason,
                Resolution.resolved_by,
            )
            .outerjoin(Resolution, Resolution.id == FindingState.last_resolution_id)
            .where(OUTCOME_SQL != "open")
            .order_by(DECIDED_AT_SQL.desc(), Finding.id.desc())
            .limit(RECENT)
        ).all():
            human = out in ("accepted", "dismissed", "rejected")
            recent.append(
                {
                    "finding_key": key,
                    "title": title,
                    "category": category,
                    "severity": severity,
                    "repository": repos.get(int(repo_id), f"#{repo_id}"),
                    "pull_request_number": int(number),
                    "outcome": out,
                    "reason": (human_reason if human else observed_reason) or "",
                    "decided_by": (human_by or "user:unknown") if human else "ido",
                    "at_utc": _iso(at, now),
                }
            )

    by_repository = sorted(
        (
            {"repository_id": rid, "full_name": repos.get(rid, f"#{rid}"), **_with_rates(c)}
            for rid, c in per_repo.items()
        ),
        key=lambda r: (-r["posted"], r["full_name"]),
    )
    return {
        "scope": "repositories" if scoped else "all",
        "days": days,
        "window_start_utc": window_start.date().isoformat(),
        "generated_at_utc": now.replace(microsecond=0).isoformat() + "Z",
        "totals": _with_rates(totals),
        "by_repository": by_repository,
        "by_category": _breakdown(per_cat, "category"),
        "by_severity": _breakdown(per_sev, "severity"),
        "by_agent": _breakdown(per_agent, "agent"),
        "recent": recent,
        "daily": [{"date": d, **_with_rates(per_day[d])} for d in sorted(per_day)],
        "pull_requests": pr_rows,
        "first_posted_at": _day(first_posted) if first_posted is not None else None,
    }
