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

Tenant isolation: exactly like /stats/spend, a key limited to some
repositories sees only those repositories' findings and reasons.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.api.v1.auth import Principal
from ido.api.v1.spend import _visible_repos
from ido.api.v1.views import AGENT_TYPE_BY_CATEGORY, _tool_name
from ido.db.models import Finding, PullRequest, Review, ReviewStatus, utcnow_naive
from ido.db.models_human import FindingState, Resolution
from ido.db.models_outcomes import FindingOutcome
from ido.outcomes import OUTCOMES, effective_outcome

MAX_DAYS = 365
RECENT = 20
_DECIDED = ("accepted", "fixed", "dismissed", "rejected", "ignored")


def agent_of(category: str, evidence: Any) -> str:
    """ "semgrep" / "codeql" for a static-tool finding, else the spec's agent
    type for the category (security, logic, quality)."""
    holder = cast(Finding, SimpleNamespace(evidence=evidence if isinstance(evidence, dict) else {}))
    tool = _tool_name(holder)
    if tool:
        return tool
    return AGENT_TYPE_BY_CATEGORY.get(category, "logic")


def _naive(at: datetime | None, default: datetime) -> datetime:
    if at is None:
        return default
    return at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo is not None else at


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
    decided_rows: list[tuple[Any, ...]] = []

    if repo_ids:
        # one query: every finding posted inline in the window, with its human
        # state and what Ido observed (no per-finding queries)
        rows = session.execute(
            select(
                Finding.id,
                Finding.external_key,
                Finding.title,
                Finding.category,
                Finding.severity,
                Finding.evidence,
                PullRequest.repository_id,
                PullRequest.number,
                Review.created_at,
                FindingState.status,
                FindingState.last_resolution_id,
                FindingState.updated_at,
                FindingOutcome.outcome,
                FindingOutcome.reason,
                FindingOutcome.updated_at,
            )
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
        ).all()
        for (
            fid,
            key,
            title,
            category,
            severity,
            evidence,
            repo_id,
            number,
            _posted_at,
            human,
            resolution_id,
            human_at,
            observed,
            observed_reason,
            observed_at,
        ) in rows:
            outcome = effective_outcome(human, observed)
            agent = agent_of(category, evidence)
            for bucket in (
                totals,
                per_repo[int(repo_id)],
                per_cat[category],
                per_sev[severity],
                per_agent[agent],
            ):
                bucket["posted"] += 1
                bucket[outcome] += 1
            if outcome != "open":
                human_decided = outcome in ("accepted", "dismissed", "rejected")
                decided_rows.append(
                    (
                        _naive(human_at if human_decided else observed_at, now),
                        fid,
                        key,
                        title,
                        category,
                        severity,
                        int(repo_id),
                        int(number),
                        outcome,
                        resolution_id if human_decided else None,
                        "" if human_decided else (observed_reason or ""),
                    )
                )

    decided_rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    recent_rows = decided_rows[:RECENT]
    reasons: dict[int, tuple[str, str]] = {}
    res_ids = [r[9] for r in recent_rows if r[9] is not None]
    if res_ids:
        reasons = {
            rid: (reason, by)
            for rid, reason, by in session.execute(
                select(Resolution.id, Resolution.reason, Resolution.resolved_by).where(
                    Resolution.id.in_(res_ids)
                )
            ).all()
        }
    recent = []
    for at, _fid, key, title, category, severity, repo_id, number, outcome, rid, why in recent_rows:
        reason, by = reasons.get(rid, (why, "ido")) if rid is not None else (why, "ido")
        recent.append(
            {
                "finding_key": key,
                "title": title,
                "category": category,
                "severity": severity,
                "repository": repos.get(repo_id, f"#{repo_id}"),
                "pull_request_number": number,
                "outcome": outcome,
                "reason": reason,
                "decided_by": by,
                "at_utc": at.replace(microsecond=0).isoformat() + "Z",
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
    }
