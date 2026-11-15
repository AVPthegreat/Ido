"""Usage and spend for the dashboard (GET /api/v1/stats/spend).

Every LLM call is already a row in `llm_spend` (ido.llm.budget). This turns
those rows into what a team lead asks: what did reviews cost this month, per
repository and per day, what does one review cost on average, and how close
are we to the caps.

Attribution: a review's calls carry its `review_job_id` (job -> PR ->
repository); a one-click fix's calls carry the fix's external key (fix ->
finding -> review -> PR -> repository). Calls that match neither (a deleted
job, a manual `review-local` run) are "unattributed".

Tenant isolation: a key limited to some repositories sees only those
repositories' spend. The organisation-wide totals, the remaining room under
the shared day/month caps and the unattributed amount would reveal other
tenants' usage, so they are null for such a key.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.api.v1.auth import Principal
from ido.core.config import get_settings
from ido.db.models import (
    Finding,
    FixRequest,
    LlmSpend,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    utcnow_naive,
)
from ido.llm.budget import day_start, month_start, spend_since

MAX_DAYS = 90


def _r(x: float | None) -> float:
    return round(float(x or 0.0), 6)


def _visible_repos(session: Session, principal: Principal) -> dict[int, str]:
    q = select(Repository.id, Repository.full_name)
    if principal.allowed_repositories is not None:
        q = q.where(Repository.full_name.in_(principal.allowed_repositories))
    return {rid: name for rid, name in session.execute(q).all()}


def _review_jobs(
    session: Session, since: datetime, repo_ids: list[int]
) -> list[tuple[uuid.UUID | None, int, int, int, float, datetime]]:
    """(job_id, repository_id, calls, tokens, cost, first_call_at) per review job."""
    if not repo_ids:
        return []
    rows = session.execute(
        select(
            LlmSpend.review_job_id,
            PullRequest.repository_id,
            func.count(LlmSpend.id),
            func.coalesce(func.sum(LlmSpend.prompt_tokens + LlmSpend.completion_tokens), 0),
            func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
            func.min(LlmSpend.created_at),
        )
        .join(ReviewJob, ReviewJob.id == LlmSpend.review_job_id)
        .join(PullRequest, PullRequest.id == ReviewJob.pull_request_id)
        .where(LlmSpend.created_at >= since, PullRequest.repository_id.in_(repo_ids))
        .group_by(LlmSpend.review_job_id, PullRequest.repository_id)
    ).all()
    return [(j, int(r), int(c), int(t), float(u), first) for j, r, c, t, u, first in rows]


def _fix_spend(
    session: Session, since: datetime, repo_ids: list[int]
) -> list[tuple[int, int, int, float, datetime]]:
    """(repository_id, calls, tokens, cost, first_call_at) per fix request."""
    if not repo_ids:
        return []
    rows = session.execute(
        select(
            PullRequest.repository_id,
            func.count(LlmSpend.id),
            func.coalesce(func.sum(LlmSpend.prompt_tokens + LlmSpend.completion_tokens), 0),
            func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
            func.min(LlmSpend.created_at),
        )
        .join(FixRequest, FixRequest.external_key == LlmSpend.fix_request_id)
        .join(Finding, Finding.id == FixRequest.finding_id)
        .join(Review, Review.id == Finding.review_id)
        .join(PullRequest, PullRequest.id == Review.pull_request_id)
        .where(LlmSpend.created_at >= since, PullRequest.repository_id.in_(repo_ids))
        .group_by(LlmSpend.fix_request_id, PullRequest.repository_id)
    ).all()
    return [(int(r), int(c), int(t), float(u), first) for r, c, t, u, first in rows]


def spend_overview(session: Session, principal: Principal, *, days: int = 30) -> dict:
    s = get_settings()
    days = max(1, min(MAX_DAYS, days))
    now = utcnow_naive()
    today = day_start(now)
    window_start = today - timedelta(days=days - 1)
    month = month_start(now)
    since = min(window_start, month)  # month totals need the whole month too

    repos = _visible_repos(session, principal)
    repo_ids = list(repos)
    scoped = principal.allowed_repositories is not None

    jobs = _review_jobs(session, since, repo_ids)
    fixes = _fix_spend(session, since, repo_ids)

    # daily series over the window, zero-filled so a chart has no gaps
    day_keys = [(window_start + timedelta(days=i)).date() for i in range(days)]
    daily: dict[date, dict] = {
        d: {"date": d.isoformat(), "cost_usd": 0.0, "calls": 0, "reviews": 0} for d in day_keys
    }
    per_repo: dict[int, dict] = defaultdict(
        lambda: {
            "reviews": 0,
            "fixes": 0,
            "calls": 0,
            "tokens": 0,
            "cost_usd": 0.0,
            "review_usd": 0.0,
        }
    )
    review_costs: list[float] = []
    mine_today = mine_month = 0.0

    for _job, repo_id, calls, tokens, cost, first in jobs:
        if first >= today:
            mine_today += cost
        if first >= month:
            mine_month += cost
        if first < window_start:
            continue
        bucket = daily.get(first.date())
        if bucket is not None:
            bucket["cost_usd"] += cost
            bucket["calls"] += calls
            bucket["reviews"] += 1
        row = per_repo[repo_id]
        row["reviews"] += 1
        row["calls"] += calls
        row["tokens"] += tokens
        row["cost_usd"] += cost
        row["review_usd"] += cost
        review_costs.append(cost)

    for repo_id, calls, tokens, cost, first in fixes:
        if first >= today:
            mine_today += cost
        if first >= month:
            mine_month += cost
        if first < window_start:
            continue
        bucket = daily.get(first.date())
        if bucket is not None:
            bucket["cost_usd"] += cost
            bucket["calls"] += calls
        row = per_repo[repo_id]
        row["fixes"] += 1
        row["calls"] += calls
        row["tokens"] += tokens
        row["cost_usd"] += cost

    by_repository = sorted(
        (
            {
                "repository_id": rid,
                "full_name": repos.get(rid, f"#{rid}"),
                "reviews": row["reviews"],
                "fixes": row["fixes"],
                "calls": row["calls"],
                "tokens": row["tokens"],
                "cost_usd": _r(row["cost_usd"]),
                "avg_review_usd": _r(row["review_usd"] / row["reviews"])
                if row["reviews"]
                else None,
            }
            for rid, row in per_repo.items()
        ),
        key=lambda r: (-r["cost_usd"], r["full_name"]),
    )

    # by role and model, inside the window, for the visible repositories only
    role_rows: list[Any] = []
    if repo_ids:
        role_rows = list(
            session.execute(
                select(
                    LlmSpend.role,
                    LlmSpend.model,
                    func.count(LlmSpend.id),
                    func.coalesce(func.sum(LlmSpend.prompt_tokens + LlmSpend.completion_tokens), 0),
                    func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
                )
                .join(ReviewJob, ReviewJob.id == LlmSpend.review_job_id)
                .join(PullRequest, PullRequest.id == ReviewJob.pull_request_id)
                .where(LlmSpend.created_at >= window_start, PullRequest.repository_id.in_(repo_ids))
                .group_by(LlmSpend.role, LlmSpend.model)
            ).all()
        )
    by_role_model = sorted(
        (
            {"role": r, "model": m, "calls": int(c), "tokens": int(t), "cost_usd": _r(u)}
            for r, m, c, t, u in role_rows
        ),
        key=lambda x: -x["cost_usd"],
    )

    n = len(review_costs)
    reviews = {
        "count": n,
        "total_usd": _r(sum(review_costs)),
        "avg_usd": _r(sum(review_costs) / n) if n else None,
        "median_usd": _r(median(review_costs)) if n else None,
        "max_usd": _r(max(review_costs)) if n else None,
    }

    if scoped:
        today_block = {"spent": _r(mine_today), "cap": None, "remaining": None}
        month_block = {"spent": _r(mine_month), "cap": None, "remaining": None}
        unattributed = None
    else:
        org_today = spend_since(session, today)
        org_month = spend_since(session, month)
        today_block = {
            "spent": _r(org_today),
            "cap": s.max_usd_per_day,
            "remaining": _r(max(0.0, s.max_usd_per_day - org_today)),
        }
        month_block = {
            "spent": _r(org_month),
            "cap": s.max_usd_per_month,
            "remaining": _r(max(0.0, s.max_usd_per_month - org_month)),
        }
        window_total = spend_since(session, window_start)
        attributed = sum(r["cost_usd"] for r in by_repository)
        unattributed = _r(max(0.0, window_total - attributed))

    return {
        "currency": "USD",
        "scope": "repositories" if scoped else "all",
        "days": days,
        "window_start_utc": window_start.date().isoformat(),
        "generated_at_utc": now.replace(microsecond=0).isoformat() + "Z",
        "today": today_block,
        "month": month_block,
        "caps": {
            "per_review_usd": s.max_usd_per_run,
            "per_review_tokens": s.max_tokens_per_run,
            "per_installation_day_usd": s.max_usd_per_installation_day,
        },
        "reviews": reviews,
        "daily": [{**v, "cost_usd": _r(v["cost_usd"])} for v in (daily[d] for d in day_keys)],
        "by_repository": by_repository,
        "by_role_model": by_role_model,
        "unattributed_usd": unattributed,
    }
