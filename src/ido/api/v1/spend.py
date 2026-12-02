"""Usage and spend for the dashboard (GET /api/v1/stats/spend).

Every LLM call is already a row in `llm_spend` (ido.llm.budget). This turns
those rows into what a team lead asks: what did reviews cost this month, per
repository and per day, what does one review cost on average, and how close
are we to the caps.

Attribution: a review's calls carry its `review_job_id` (job -> PR ->
repository); a one-click fix's calls carry the fix's external key (fix ->
finding -> review -> PR -> repository). Calls that match neither (a deleted
job, a manual `review-local` run) are "unattributed". Money is counted on the
UTC day of each call (a review that spans midnight is split across both days);
a review is counted once, on the day of its first call.

Tenant isolation: a key limited to some repositories sees only those
repositories' spend. The organisation-wide totals, the remaining room under
the shared day/month caps and the unattributed amount would reveal other
tenants' usage, so they are null for such a key.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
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
        # a `student` sees no class-wide totals for the repositories where they see only
        # their own pull requests (spend and acceptance would reveal classmates' work)
        visible = principal.allowed_repositories - principal.own_only_repositories
        q = q.where(Repository.full_name.in_(visible))
    return {rid: name for rid, name in session.execute(q).all()}


_TOKENS = LlmSpend.prompt_tokens + LlmSpend.completion_tokens


def _day(value: object) -> str:
    """func.date() is a str on SQLite and a date on Postgres: one ISO form."""
    return str(value)[:10]


def _attributed(kind: str, *cols: Any) -> Any:
    """select(cols) over the calls of one kind ("review" or "fix"), joined to
    the PR so `PullRequest.repository_id` is available for filtering."""
    q = select(*cols)
    if kind == "review":
        return q.join(ReviewJob, ReviewJob.id == LlmSpend.review_job_id).join(
            PullRequest, PullRequest.id == ReviewJob.pull_request_id
        )
    return (
        q.join(FixRequest, FixRequest.external_key == LlmSpend.fix_request_id)
        .join(Finding, Finding.id == FixRequest.finding_id)
        .join(Review, Review.id == Finding.review_id)
        .join(PullRequest, PullRequest.id == Review.pull_request_id)
    )


def _sum_since(session: Session, since: datetime, repo_ids: list[int]) -> float:
    total = 0.0
    for kind in ("review", "fix"):
        total += float(
            session.scalar(
                _attributed(kind, func.coalesce(func.sum(LlmSpend.cost_usd), 0.0)).where(
                    LlmSpend.created_at >= since, PullRequest.repository_id.in_(repo_ids)
                )
            )
            or 0.0
        )
    return total


def spend_overview(session: Session, principal: Principal, *, days: int = 30) -> dict:
    s = get_settings()
    days = max(1, min(MAX_DAYS, days))
    now = utcnow_naive()
    today = day_start(now)
    window_start = today - timedelta(days=days - 1)
    month = month_start(now)

    repos = _visible_repos(session, principal)
    repo_ids = list(repos)
    scoped = principal.allowed_repositories is not None
    in_window = (LlmSpend.created_at >= window_start, PullRequest.repository_id.in_(repo_ids))

    day_keys = [(window_start + timedelta(days=i)).date().isoformat() for i in range(days)]
    daily: dict[str, dict] = {
        d: {
            "date": d,
            "cost_usd": 0.0,
            "calls": 0,
            "reviews": 0,
            "all_reviews": 0,
            "static_only_reviews": 0,
        }
        for d in day_keys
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
    roles: dict[tuple[str, str], dict] = {}
    review_costs: list[float] = []

    if repo_ids:
        # money and calls per repository and UTC day of each call
        for kind in ("review", "fix"):
            day_col = func.date(LlmSpend.created_at)
            for repo_id, day, calls, tokens, cost in session.execute(
                _attributed(
                    kind,
                    PullRequest.repository_id,
                    day_col,
                    func.count(LlmSpend.id),
                    func.coalesce(func.sum(_TOKENS), 0),
                    func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
                )
                .where(*in_window)
                .group_by(PullRequest.repository_id, day_col)
            ).all():
                bucket = daily.get(_day(day))
                if bucket is not None:
                    bucket["cost_usd"] += float(cost)
                    bucket["calls"] += int(calls)
                row = per_repo[int(repo_id)]
                row["calls"] += int(calls)
                row["tokens"] += int(tokens)
                row["cost_usd"] += float(cost)
                if kind == "review":
                    row["review_usd"] += float(cost)

            # per role and model (fixes included, so the table sums to the total)
            for role, model, calls, tokens, cost in session.execute(
                _attributed(
                    kind,
                    LlmSpend.role,
                    LlmSpend.model,
                    func.count(LlmSpend.id),
                    func.coalesce(func.sum(_TOKENS), 0),
                    func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
                )
                .where(*in_window)
                .group_by(LlmSpend.role, LlmSpend.model)
            ).all():
                r = roles.setdefault(
                    (role, model),
                    {"role": role, "model": model, "calls": 0, "tokens": 0, "cost_usd": 0.0},
                )
                r["calls"] += int(calls)
                r["tokens"] += int(tokens)
                r["cost_usd"] += float(cost)

        # reviews: one per job, on the day of its first call in the window
        for _job, repo_id, cost, first in session.execute(
            _attributed(
                "review",
                LlmSpend.review_job_id,
                PullRequest.repository_id,
                func.coalesce(func.sum(LlmSpend.cost_usd), 0.0),
                func.min(LlmSpend.created_at),
            )
            .where(*in_window)
            .group_by(LlmSpend.review_job_id, PullRequest.repository_id)
        ).all():
            per_repo[int(repo_id)]["reviews"] += 1
            review_costs.append(float(cost))
            bucket = daily.get(first.date().isoformat())
            if bucket is not None:
                bucket["reviews"] += 1

        for repo_id, _fix in session.execute(
            _attributed("fix", PullRequest.repository_id, LlmSpend.fix_request_id)
            .where(*in_window)
            .group_by(PullRequest.repository_id, LlmSpend.fix_request_id)
        ).all():
            per_repo[int(repo_id)]["fixes"] += 1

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
    by_role_model = sorted(
        ({**r, "cost_usd": _r(r["cost_usd"])} for r in roles.values()),
        key=lambda x: -x["cost_usd"],
    )

    # incremental re-review (review/incremental.py): what reviewing only the
    # changed hunks, or skipping a push, saved (an estimate stored per review)
    saved_usd = 0.0
    incremental_reviews = 0
    skipped_pushes = 0
    repo_context_tokens = 0
    repo_context_usd = 0.0
    repo_context_reviews = 0
    if repo_ids:
        for (models,) in session.execute(
            select(Review.models)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .where(
                Review.created_at >= window_start,
                PullRequest.repository_id.in_(repo_ids),
            )
        ).all():
            rc = (models or {}).get("repo_context") if isinstance(models, dict) else None
            if isinstance(rc, dict):
                # repository context beyond the diff (review/repo_context.py)
                repo_context_tokens += int(rc.get("extra_input_tokens") or 0)
                repo_context_usd += float(rc.get("usd_estimate") or 0.0)
                if int(rc.get("tokens") or 0) > 0:
                    repo_context_reviews += 1
            meta = (models or {}).get("incremental") if isinstance(models, dict) else None
            if not isinstance(meta, dict):
                continue
            saved_usd += float(meta.get("saved_usd_estimate") or 0.0)
            if meta.get("mode") == "incremental":
                incremental_reviews += 1
            elif meta.get("mode") == "skip":
                skipped_pushes += 1

    # every review in the window (AI or not) by how it ran (views.review_mode)
    from ido.api.v1.overview import first_review_day, first_spend_day, reviews_with_modes
    from ido.api.v1.views import is_static_only, mode_counts

    all_reviews = reviews_with_modes(session, repo_ids, window_start)
    for review, _repo_id, mode in all_reviews:
        bucket = daily.get(review.created_at.date().isoformat())
        if bucket is not None:
            bucket["all_reviews"] += 1
            if is_static_only(mode):
                bucket["static_only_reviews"] += 1

    n = len(review_costs)
    reviews = {
        "saved_usd": _r(saved_usd),
        "incremental": incremental_reviews,
        "skipped_pushes": skipped_pushes,
        "repo_context_reviews": repo_context_reviews,
        "repo_context_tokens": repo_context_tokens,
        "repo_context_usd": _r(repo_context_usd),
        "count": n,
        "total_usd": _r(sum(review_costs)),
        "avg_usd": _r(sum(review_costs) / n) if n else None,
        "median_usd": _r(median(review_costs)) if n else None,
        "max_usd": _r(max(review_costs)) if n else None,
    }

    if scoped:
        mine_today = _sum_since(session, today, repo_ids) if repo_ids else 0.0
        mine_month = _sum_since(session, month, repo_ids) if repo_ids else 0.0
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
        attributed = sum(row["cost_usd"] for row in per_repo.values())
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
        "daily": [{**daily[d], "cost_usd": _r(daily[d]["cost_usd"])} for d in day_keys],
        "review_modes": mode_counts(mode for _, _, mode in all_reviews),
        "spend_tracking_since": first_spend_day(session, repo_ids, scoped),
        "first_review_at": first_review_day(session, repo_ids),
        "by_repository": by_repository,
        "by_role_model": by_role_model,
        "unattributed_usd": unattributed,
    }
