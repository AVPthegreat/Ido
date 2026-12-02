"""The dashboard's landing page (GET /api/v1/stats/overview).

One answer to "what has Ido done for us in the last N days": reviews by how
they ran (AI, static only and why, skipped), new findings by severity and
category, what is still open, what it cost and how long a review takes.

Definitions (all UTC; the window is today back N-1 days, like /stats/spend):
- reviews: by `reviews.created_at`; each gets a mode (views.review_mode).
- findings: findings that passed the verification gate, deduplicated per
  (pull request, finding key) and counted on the day first seen. (Keys are
  unique per finding row; a claim repeated on a later push is stored
  gate-rejected, so it is not counted twice.)
- open findings: open, gate-passed findings in each PR's latest review (now).
- clean pull requests: reviewed in the window, latest review has no finding.
- time to review: `finished_at - enqueued_at` of succeeded jobs that finished
  in the window, skipped pushes excluded.
- cost: LLM spend attributed to repositories exactly like /stats/spend.

Tenant isolation: the repositories of `spend._visible_repos`.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.api.v1.auth import Principal
from ido.api.v1.spend import _attributed, _day, _r, _visible_repos
from ido.api.v1.views import (
    chunks,
    is_static_only,
    iso,
    latest_review_ids,
    mode_counts,
    mode_events,
    review_mode,
)
from ido.db.models import (
    Finding,
    LlmSpend,
    PullRequest,
    Review,
    ReviewJob,
    utcnow_naive,
)
from ido.db.models_human import FindingState, FindingStatus
from ido.llm.budget import day_start

MAX_DAYS = 365
TOP_REPOSITORIES = 10
NOTABLE = 10
SEVERITIES = ("critical", "high", "medium", "low")


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(ordered) - 1)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo), 2)


def _latest_review_subquery() -> Any:
    return (
        select(Review.pull_request_id, func.max(Review.id).label("rid"))
        .group_by(Review.pull_request_id)
        .subquery()
    )


def open_findings_by_repo_severity(
    session: Session, repo_ids: list[int]
) -> dict[int, dict[str, int]]:
    """repository id -> severity -> open gate-passed findings in each PR's latest review."""
    out: dict[int, dict[str, int]] = defaultdict(dict)
    if not repo_ids:
        return out
    latest = _latest_review_subquery()
    for repo_id, sev, n in session.execute(
        select(PullRequest.repository_id, Finding.severity, func.count(Finding.id))
        .join(latest, latest.c.rid == Finding.review_id)
        .join(PullRequest, PullRequest.id == latest.c.pull_request_id)
        .outerjoin(FindingState, FindingState.finding_id == Finding.id)
        .where(
            PullRequest.repository_id.in_(repo_ids),
            Finding.gate_status != "rejected",
            (FindingState.status.is_(None)) | (FindingState.status == FindingStatus.open.value),
        )
        .group_by(PullRequest.repository_id, Finding.severity)
    ).all():
        out[int(repo_id)][str(sev)] = int(n)
    return out


def first_spend_day(session: Session, repo_ids: list[int], scoped: bool) -> str | None:
    """Day of the first recorded model call (all of them, or the visible repositories')."""
    if not scoped:
        first = session.scalar(select(func.min(LlmSpend.created_at)))
        return _day(first) if first is not None else None
    if not repo_ids:
        return None
    days = [
        session.scalar(
            _attributed(kind, func.min(LlmSpend.created_at)).where(
                PullRequest.repository_id.in_(repo_ids)
            )
        )
        for kind in ("review", "fix")
    ]
    found = [d for d in days if d is not None]
    return _day(min(found)) if found else None


def first_review_day(session: Session, repo_ids: list[int]) -> str | None:
    if not repo_ids:
        return None
    first = session.scalar(
        select(func.min(Review.created_at))
        .join(PullRequest, PullRequest.id == Review.pull_request_id)
        .where(PullRequest.repository_id.in_(repo_ids))
    )
    return _day(first) if first is not None else None


def reviews_with_modes(
    session: Session, repo_ids: list[int], since: datetime
) -> list[tuple[Review, int, str]]:
    """(review, repository id, mode) for every review created since `since`."""
    if not repo_ids:
        return []
    rows = session.execute(
        select(Review, PullRequest.repository_id)
        .join(PullRequest, PullRequest.id == Review.pull_request_id)
        .where(Review.created_at >= since, PullRequest.repository_id.in_(repo_ids))
    ).all()
    events = mode_events(session, [r.review_job_id for r, _ in rows])
    return [(r, int(repo), review_mode(r, events.get(r.review_job_id))[0]) for r, repo in rows]


def overview(session: Session, principal: Principal, *, days: int = 30) -> dict:
    days = max(1, min(MAX_DAYS, days))
    now = utcnow_naive()
    window_start = day_start(now) - timedelta(days=days - 1)
    repos = _visible_repos(session, principal)
    repo_ids = list(repos)
    scoped = principal.allowed_repositories is not None

    day_keys = [(window_start + timedelta(days=i)).date().isoformat() for i in range(days)]
    daily: dict[str, dict[str, Any]] = {
        d: {
            "date": d,
            "reviews": 0,
            "ai_reviews": 0,
            "static_only_reviews": 0,
            "skipped_reviews": 0,
            "findings": 0,
            **{s: 0 for s in SEVERITIES},
            "cost_usd": 0.0,
            "median_minutes_to_review": None,
        }
        for d in day_keys
    }
    per_repo: dict[int, dict[str, Any]] = defaultdict(
        lambda: {
            "prs": set(),
            "reviews": 0,
            "findings": 0,
            "critical": 0,
            "high": 0,
            "cost_usd": 0.0,
        }
    )

    # --- reviews and how they ran
    reviewed = reviews_with_modes(session, repo_ids, window_start)
    reviewed_prs: set[int] = set()
    for review, repo_id, mode in reviewed:
        reviewed_prs.add(review.pull_request_id)
        per_repo[repo_id]["prs"].add(review.pull_request_id)
        per_repo[repo_id]["reviews"] += 1
        bucket = daily.get(review.created_at.date().isoformat())
        if bucket is None:
            continue
        bucket["reviews"] += 1
        if mode == "ai":
            bucket["ai_reviews"] += 1
        elif mode == "skipped":
            bucket["skipped_reviews"] += 1
        elif is_static_only(mode):
            bucket["static_only_reviews"] += 1

    # --- new findings, first seen in the window
    by_severity: dict[str, int] = defaultdict(int)
    by_category: dict[str, int] = defaultdict(int)
    seen: dict[tuple[int, str], tuple[datetime, int, str, str]] = {}
    if repo_ids:
        for pr_id, repo_id, key, created, sev, cat in session.execute(
            select(
                PullRequest.id,
                PullRequest.repository_id,
                Finding.external_key,
                Finding.created_at,
                Finding.severity,
                Finding.category,
            )
            .join(Review, Review.id == Finding.review_id)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .where(
                PullRequest.repository_id.in_(repo_ids),
                Finding.gate_status != "rejected",
                Finding.created_at >= window_start,
            )
        ).all():
            k = (int(pr_id), str(key))
            if k not in seen or created < seen[k][0]:
                seen[k] = (created, int(repo_id), str(sev), str(cat))
    for created, repo_id, sev, cat in seen.values():
        by_severity[sev] += 1
        by_category[cat] += 1
        row = per_repo[repo_id]
        row["findings"] += 1
        if sev in ("critical", "high"):
            row[sev] += 1
        bucket = daily.get(created.date().isoformat())
        if bucket is not None:
            bucket["findings"] += 1
            if sev in SEVERITIES:
                bucket[sev] += 1

    # --- cost, attributed like /stats/spend
    total_cost = 0.0
    if repo_ids:
        day_col = func.date(LlmSpend.created_at)
        for kind in ("review", "fix"):
            for repo_id, day, cost in session.execute(
                _attributed(
                    kind,
                    PullRequest.repository_id,
                    day_col,
                    func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
                )
                .where(
                    LlmSpend.created_at >= window_start,
                    PullRequest.repository_id.in_(repo_ids),
                )
                .group_by(PullRequest.repository_id, day_col)
            ).all():
                total_cost += float(cost)
                per_repo[int(repo_id)]["cost_usd"] += float(cost)
                bucket = daily.get(_day(day))
                if bucket is not None:
                    bucket["cost_usd"] += float(cost)

    # --- time to review (succeeded jobs that finished in the window, skips excluded)
    minutes: list[float] = []
    minutes_by_day: dict[str, list[float]] = defaultdict(list)
    if repo_ids:
        skipped_jobs = select(Review.review_job_id).where(Review.status == "skipped")
        for enqueued, finished in session.execute(
            select(ReviewJob.enqueued_at, ReviewJob.finished_at)
            .join(PullRequest, PullRequest.id == ReviewJob.pull_request_id)
            .where(
                PullRequest.repository_id.in_(repo_ids),
                ReviewJob.status == "succeeded",
                ReviewJob.finished_at.is_not(None),
                ReviewJob.finished_at >= window_start,
                ReviewJob.id.not_in(skipped_jobs),
            )
        ).all():
            if enqueued is None or finished is None:
                continue
            if finished.tzinfo is not None:
                finished = finished.replace(tzinfo=None) - (finished.utcoffset() or timedelta(0))
            if enqueued.tzinfo is not None:
                enqueued = enqueued.replace(tzinfo=None) - (enqueued.utcoffset() or timedelta(0))
            m = max(0.0, (finished - enqueued).total_seconds() / 60.0)
            minutes.append(m)
            minutes_by_day[finished.date().isoformat()].append(m)
    for d, values in minutes_by_day.items():
        if d in daily:
            daily[d]["median_minutes_to_review"] = round(median(values), 2)

    # --- what is open now, clean PRs
    open_by_repo = open_findings_by_repo_severity(session, repo_ids)
    clean = 0
    if reviewed_prs:
        latest = latest_review_ids(session, reviewed_prs)
        with_findings: set[int] = set()
        for part in chunks(list(latest.values())):
            with_findings.update(
                int(r)
                for r in session.scalars(
                    select(Finding.review_id)
                    .where(Finding.review_id.in_(part), Finding.gate_status != "rejected")
                    .distinct()
                )
            )
        clean = sum(1 for rid in latest.values() if rid not in with_findings)

    # --- notable findings: latest critical/high in the window
    notable: list[dict[str, Any]] = []
    if repo_ids:
        for f, pr in session.execute(
            select(Finding, PullRequest)
            .join(Review, Review.id == Finding.review_id)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .where(
                PullRequest.repository_id.in_(repo_ids),
                Finding.gate_status != "rejected",
                Finding.severity.in_(("critical", "high")),
                Finding.created_at >= window_start,
            )
            .order_by(Finding.created_at.desc(), Finding.id.desc())
            .limit(NOTABLE)
        ).all():
            notable.append(
                {
                    "finding_id": f.id,
                    "key": f.external_key,
                    "title": f.title,
                    "severity": f.severity,
                    "category": f.category,
                    "repository_id": pr.repository_id,
                    "repository": repos.get(pr.repository_id, f"#{pr.repository_id}"),
                    "pull_request_id": pr.id,
                    "pull_request_number": pr.number,
                    "pull_request_title": pr.title or f"Pull request #{pr.number}",
                    "file_path": f.file_path,
                    "line_start": f.line_start,
                    "created_at": iso(f.created_at),
                }
            )

    # --- totals
    total_prs = 0
    active_repos = 0
    if repo_ids:
        total_prs = int(
            session.scalar(
                select(func.count(PullRequest.id)).where(PullRequest.repository_id.in_(repo_ids))
            )
            or 0
        )
        active_repos = int(
            session.scalar(
                select(func.count(func.distinct(PullRequest.repository_id)))
                .join(Review, Review.pull_request_id == PullRequest.id)
                .where(PullRequest.repository_id.in_(repo_ids))
            )
            or 0
        )
    open_total = sum(n for sevs in open_by_repo.values() for n in sevs.values())

    top = sorted(
        (
            {
                "repository_id": rid,
                "full_name": repos.get(rid, f"#{rid}"),
                "pull_requests": len(row["prs"]),
                "reviews": row["reviews"],
                "findings": row["findings"],
                "critical": row["critical"],
                "high": row["high"],
                "open_findings": sum(open_by_repo.get(rid, {}).values()),
                "cost_usd": _r(row["cost_usd"]),
            }
            for rid, row in per_repo.items()
        ),
        key=lambda r: (-r["reviews"], -r["findings"], r["full_name"]),
    )[:TOP_REPOSITORIES]

    return {
        "scope": "repositories" if scoped else "all",
        "days": days,
        "window_start_utc": window_start.date().isoformat(),
        "generated_at_utc": now.replace(microsecond=0).isoformat() + "Z",
        "totals": {
            "repositories": len(repo_ids),
            "active_repositories": active_repos,
            "pull_requests": total_prs,
            "pull_requests_reviewed": len(reviewed_prs),
            "reviews": len(reviewed),
            "findings": len(seen),
            "open_findings": open_total,
            "cost_usd": _r(total_cost),
            "clean_pull_requests": clean,
        },
        "review_modes": mode_counts(mode for _, _, mode in reviewed),
        "daily": [{**daily[d], "cost_usd": _r(daily[d]["cost_usd"])} for d in day_keys],
        "findings_by_severity": dict(by_severity),
        "findings_by_category": [
            {"category": c, "count": n}
            for c, n in sorted(by_category.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "top_repositories": top,
        "notable_findings": notable,
        "time_to_review": {
            "count": len(minutes),
            "p50_minutes": _pct(minutes, 0.5),
            "p90_minutes": _pct(minutes, 0.9),
        },
        "spend_tracking_since": first_spend_day(session, repo_ids, scoped),
        "first_review_at": first_review_day(session, repo_ids),
    }
