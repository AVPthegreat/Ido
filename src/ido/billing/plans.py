"""Plans and the monthly review limit (checked by the worker before every review).

Effective plan of a tenant:
  - an `active` subscription                      -> its plan and seats
  - `past_due` within IDO_BILLING_GRACE_DAYS     -> its plan (banner: payment failed)
  - `past_due` after the grace period            -> Free
  - `cancelled` until `current_period_end`       -> its plan (already paid for), then Free
  - nothing / `pending`                          -> Free

Limits: Free covers `max_repositories` repositories (the admin picks which; default the
oldest registered) and `reviews_per_month` reviews. Team allows `reviews_per_month x seats`
reviews (pooled) on any repository. A review over the limit is NOT run and NOT charged:
the job ends as `job_skipped_plan_limit`, the PR gets one clear comment per month, and
the dashboard shows a banner. Ido never bills overage (no surprise charges).

These limits sit alongside the cost caps in ido.llm.budget, which still apply to every
review a plan allows. Installations without a tenant (operator-run, self-serve off) have
no plan limits, exactly as before.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.core.config import get_settings
from ido.db.models import Repository, utcnow_naive
from ido.db.models_billing import (
    Plan,
    PlanUsage,
    Subscription,
    SubscriptionStatus,
    Tenant,
)

# Kept equal to the seed in migration billing_0001 (sqlite tests create tables
# with create_all, so the rows are inserted on first use).
SEED_PLANS: list[dict] = [
    {
        "code": "free",
        "name": "Free",
        "reviews_per_month": 50,
        "max_repositories": 1,
        "per_seat": False,
        "price_inr_paise": 0,
        "price_usd_cents": 0,
        "is_active": True,
    },
    {
        "code": "team",
        "name": "Team",
        "reviews_per_month": 200,
        "max_repositories": None,
        "per_seat": True,
        "price_inr_paise": 69900,
        "price_usd_cents": 1500,
        "is_active": True,
    },
]
FREE = "free"
TEAM = "team"


def ensure_plans(session: Session) -> None:
    have = set(session.scalars(select(Plan.code)))
    for row in SEED_PLANS:
        if row["code"] not in have:
            session.add(Plan(**row))
    session.flush()


def get_plan(session: Session, code: str) -> Plan:
    plan = session.get(Plan, code)
    if plan is None:
        ensure_plans(session)
        plan = session.get(Plan, code)
    if plan is None:
        raise LookupError(f"no plan {code!r}")
    return plan


def period_of(now: datetime) -> str:
    return f"{now.year:04d}-{now.month:02d}"


def next_period_start(now: datetime) -> datetime:
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (first + timedelta(days=32)).replace(day=1)


@dataclass(frozen=True)
class EffectivePlan:
    plan: Plan
    seats: int
    review_limit: int
    max_repositories: int | None
    subscription: Subscription | None
    # active | grace (past_due, still on the plan) | lapsed (past_due too long)
    # | ending (cancelled, paid until period end) | free
    state: str


def current_subscription(session: Session, tenant_id: int) -> Subscription | None:
    """The subscription that decides the plan: the newest paying one (active or
    past_due), else the newest cancelled one (paid until its period end). A checkout
    that was never paid (`pending`) never counts."""
    for statuses in (
        (SubscriptionStatus.active.value, SubscriptionStatus.past_due.value),
        (SubscriptionStatus.cancelled.value,),
    ):
        sub = session.scalar(
            select(Subscription)
            .where(Subscription.tenant_id == tenant_id, Subscription.status.in_(statuses))
            .order_by(Subscription.id.desc())
            .limit(1)
        )
        if sub is not None:
            return sub
    return None


def effective_plan(session: Session, tenant: Tenant, now: datetime | None = None) -> EffectivePlan:
    now = now or utcnow_naive()
    sub = current_subscription(session, tenant.id)
    state = "free"
    if sub is not None:
        if sub.status == SubscriptionStatus.active.value:
            state = "active"
        elif sub.status == SubscriptionStatus.past_due.value:
            since = sub.past_due_since or now
            grace = timedelta(days=max(0, get_settings().billing_grace_days))
            state = "grace" if now < since + grace else "lapsed"
        elif (
            sub.status == SubscriptionStatus.cancelled.value
            and sub.current_period_end is not None
            and now < sub.current_period_end
        ):
            state = "ending"
    if state in ("active", "grace", "ending") and sub is not None:
        plan = get_plan(session, sub.plan_code)
        seats = max(1, sub.seats) if plan.per_seat else 1
    else:
        plan = get_plan(session, FREE)
        seats = 1
    return EffectivePlan(
        plan=plan,
        seats=seats,
        review_limit=plan.reviews_per_month * seats,
        max_repositories=plan.max_repositories,
        subscription=sub,
        state=state,
    )


def reviews_used(session: Session, tenant_id: int, now: datetime | None = None) -> int:
    period = period_of(now or utcnow_naive())
    return int(
        session.scalar(
            select(func.count(PlanUsage.id)).where(
                PlanUsage.tenant_id == tenant_id, PlanUsage.period == period
            )
        )
        or 0
    )


def covered_repository_ids(session: Session, tenant: Tenant, limit: int | None) -> set[int] | None:
    """Repositories the plan covers; None = all. The admin's pick first, then the oldest."""
    if limit is None:
        return None
    active = list(
        session.scalars(
            select(Repository.id)
            .where(
                Repository.installation_id == tenant.installation_id,
                Repository.is_active.is_(True),
            )
            .order_by(Repository.id)
        )
    )
    picked = [rid for rid in (tenant.covered_repository_ids or []) if rid in active]
    for rid in active:
        if len(picked) >= limit:
            break
        if rid not in picked:
            picked.append(rid)
    return set(picked[:limit])


@dataclass(frozen=True)
class PlanDecision:
    allowed: bool
    reason: str = ""  # "" | review_limit | repository_not_covered
    message: str = ""
    tenant: Tenant | None = None
    period: str = ""


def _lock_tenant(session: Session, tenant_id: int) -> Tenant | None:
    """Serialise reservations of one tenant (Postgres row lock; no-op on sqlite)."""
    return session.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())


def reserve_review(
    session: Session, *, job_id: uuid.UUID, repository: Repository, now: datetime | None = None
) -> PlanDecision:
    """Count this review against the tenant's plan, or refuse it. Caller commits.

    Idempotent per job: a retried job that already reserved is allowed again without
    being counted twice.
    """
    tenant = session.scalar(
        select(Tenant).where(Tenant.installation_id == repository.installation_id)
    )
    if tenant is None:
        return PlanDecision(allowed=True)  # operator-run installation: no plan
    now = now or utcnow_naive()
    period = period_of(now)
    if session.scalar(select(PlanUsage.id).where(PlanUsage.review_job_id == job_id)) is not None:
        return PlanDecision(allowed=True, tenant=tenant, period=period)
    tenant = _lock_tenant(session, tenant.id) or tenant
    eff = effective_plan(session, tenant, now)
    covered = covered_repository_ids(session, tenant, eff.max_repositories)
    reset_day = next_period_start(now)
    resets = f"{reset_day.day} {reset_day:%B %Y}"
    # PR comments are public on public repositories: they never name the team, the
    # plan or other repositories (private names). The dashboard shows the details.
    if covered is not None and repository.id not in covered:
        return PlanDecision(
            allowed=False,
            reason="repository_not_covered",
            message=(
                "Ido did not review this pull request: this repository is not covered by "
                "its team's current Ido plan. Nothing was charged. A team admin can see the "
                "details and change this in the Ido dashboard."
            ),
            tenant=tenant,
            period=period,
        )
    used = reviews_used(session, tenant.id, now)
    if used >= eff.review_limit:
        return PlanDecision(
            allowed=False,
            reason="review_limit",
            message=(
                "Ido paused reviews for this repository: its team's monthly review limit "
                f"is used. Reviews resume on {resets} (UTC). Nothing was charged. A team "
                "admin can see the details in the Ido dashboard."
            ),
            tenant=tenant,
            period=period,
        )
    session.add(
        PlanUsage(
            tenant_id=tenant.id,
            review_job_id=job_id,
            repository_id=repository.id,
            period=period,
            created_at=now,
        )
    )
    session.flush()
    return PlanDecision(allowed=True, tenant=tenant, period=period)


def release_review(session: Session, job_id: uuid.UUID) -> bool:
    """Give a counted review back (the job made no model call). Caller commits."""
    row = session.scalar(select(PlanUsage).where(PlanUsage.review_job_id == job_id))
    if row is None:
        return False
    session.delete(row)
    session.flush()
    return True


def check_extra_llm_work(session: Session, repository: Repository) -> PlanDecision:
    """For model work that is not a review (one-click fix previews): refused when the
    team's plan does not cover the repository or its monthly reviews are used up.
    Nothing is counted (fixes are covered by the cost caps)."""
    tenant = session.scalar(
        select(Tenant).where(Tenant.installation_id == repository.installation_id)
    )
    if tenant is None:
        return PlanDecision(allowed=True)
    now = utcnow_naive()
    eff = effective_plan(session, tenant, now)
    covered = covered_repository_ids(session, tenant, eff.max_repositories)
    if covered is not None and repository.id not in covered:
        return PlanDecision(
            allowed=False,
            reason="repository_not_covered",
            message=f"the {eff.plan.name} plan does not cover this repository",
            tenant=tenant,
        )
    if reviews_used(session, tenant.id, now) >= eff.review_limit:
        return PlanDecision(
            allowed=False,
            reason="review_limit",
            message=f"this month's {eff.plan.name} plan limit is used",
            tenant=tenant,
        )
    return PlanDecision(allowed=True, tenant=tenant)
