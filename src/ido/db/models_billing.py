"""Self-serve teams (tenants), plans and billing (docs/billing.md).

A *tenant* is one GitHub App installation that signed up by itself: the person
who installed the App (the webhook's `sender`, by numeric GitHub id) is its
first admin. Members see exactly the repositories of their tenants'
installations (computed per request in `ido.api.v1.auth.authenticate`).

Money state lives in `subscriptions`; the provider (Razorpay or Stripe) is the
source of truth and changes it only through signed webhooks. `billing_events`
makes every webhook idempotent (provider event id AND body hash are unique),
and `plan_usage` counts reviews per tenant per UTC month for the plan limits
(one row per review job, so a retried job is never counted twice).
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ido.db.base import Base

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class TenantRole(enum.StrEnum):
    admin = "admin"  # invite/remove people, choose the plan, pay; teaching view
    instructor = "instructor"  # teaching (faculty) view of the team; sees and resolves
    member = "member"  # sees and resolves findings of the team's repositories; no teaching view
    student = "student"  # sees only their OWN pull requests (by GitHub numeric id)


TENANT_ROLES = tuple(r.value for r in TenantRole)
TEACHING_ROLES = (TenantRole.admin.value, TenantRole.instructor.value)


class SubscriptionStatus(enum.StrEnum):
    pending = "pending"  # checkout created, nothing paid yet
    active = "active"
    past_due = "past_due"  # a renewal failed; plan kept for IDO_BILLING_GRACE_DAYS
    cancelled = "cancelled"  # plan kept until current_period_end, then Free


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(primary_key=True)
    installation_id: Mapped[int] = mapped_column(
        sa.ForeignKey("installations.id"), unique=True, index=True
    )
    name: Mapped[str] = mapped_column(sa.Text)  # the GitHub account the App is installed on
    # GitHub's numeric id of that account. A team belongs to the ACCOUNT, not to one
    # installation id: uninstall + reinstall reattaches the same team (its usage this
    # month and its subscription), so reinstalling never resets the Free quota.
    github_account_id: Mapped[int | None] = mapped_column(
        sa.BigInteger, unique=True, index=True, default=None
    )
    status: Mapped[str] = mapped_column(sa.Text, default="active")  # active | removed
    created_by_github_id: Mapped[int | None] = mapped_column(sa.BigInteger, default=None)
    # Free plan only: which repositories (ids) the plan covers. None = the oldest ones.
    covered_repository_ids: Mapped[list | None] = mapped_column(JSONVariant, default=None)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class TenantMember(Base):
    __tablename__ = "tenant_members"
    __table_args__ = (sa.UniqueConstraint("tenant_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        sa.ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(sa.Text, default=TenantRole.member.value)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class TenantInvite(Base):
    """An admin's invite, bound to the GitHub numeric id looked up when it was made.

    It is accepted at that account's next "Sign in with GitHub". The login is kept
    only for display: a renamed login re-registered by someone else does not match.
    """

    __tablename__ = "tenant_invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        sa.ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    github_login: Mapped[str] = mapped_column(sa.Text)
    github_id: Mapped[int] = mapped_column(sa.BigInteger, index=True)
    role: Mapped[str] = mapped_column(sa.Text, default=TenantRole.member.value)
    invited_by_user_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime] = mapped_column()
    accepted_at: Mapped[datetime | None] = mapped_column(default=None)
    accepted_user_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    revoked_at: Mapped[datetime | None] = mapped_column(default=None)
    # A former member of a team that was uninstalled and reinstalled: they do not come
    # back on their own; a current admin confirms them (and they never bind at sign-in
    # until then).
    needs_confirmation: Mapped[bool] = mapped_column(default=False)


class Plan(Base):
    """Plans live in the database (seeded by migration billing_0001)."""

    __tablename__ = "plans"

    code: Mapped[str] = mapped_column(sa.Text, primary_key=True)  # free | team
    name: Mapped[str] = mapped_column(sa.Text)
    # per month; for a per-seat plan this is per seat (pooled across the team)
    reviews_per_month: Mapped[int] = mapped_column(sa.Integer)
    max_repositories: Mapped[int | None] = mapped_column(sa.Integer, default=None)  # None = any
    per_seat: Mapped[bool] = mapped_column(default=False)
    price_inr_paise: Mapped[int] = mapped_column(sa.Integer, default=0)  # per seat per month
    price_usd_cents: Mapped[int] = mapped_column(sa.Integer, default=0)  # per seat per month
    is_active: Mapped[bool] = mapped_column(default=True)


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(sa.ForeignKey("tenants.id"), index=True)
    provider: Mapped[str] = mapped_column(sa.Text)  # razorpay | stripe
    plan_code: Mapped[str] = mapped_column(sa.ForeignKey("plans.code"))
    status: Mapped[str] = mapped_column(sa.Text, default=SubscriptionStatus.pending.value)
    seats: Mapped[int] = mapped_column(sa.Integer, default=1)
    currency: Mapped[str] = mapped_column(sa.Text)  # INR | USD
    provider_subscription_id: Mapped[str | None] = mapped_column(
        sa.Text, unique=True, index=True, default=None
    )
    provider_checkout_id: Mapped[str | None] = mapped_column(
        sa.Text, unique=True, index=True, default=None
    )
    provider_customer_id: Mapped[str | None] = mapped_column(sa.Text, default=None)
    provider_item_id: Mapped[str | None] = mapped_column(sa.Text, default=None)
    # the hosted checkout page, reused while the same checkout is still open
    checkout_url: Mapped[str | None] = mapped_column(sa.Text, default=None)
    current_period_end: Mapped[datetime | None] = mapped_column(default=None)
    past_due_since: Mapped[datetime | None] = mapped_column(default=None)
    cancel_at_period_end: Mapped[bool] = mapped_column(default=False)
    # creation time of the newest provider event applied: older ones never undo it
    last_event_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class BillingEvent(Base):
    """One processed provider webhook: replays and redeliveries are no-ops."""

    __tablename__ = "billing_events"
    __table_args__ = (
        sa.UniqueConstraint("provider", "event_id"),
        sa.UniqueConstraint("provider", "payload_sha256"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(sa.Text)
    event_id: Mapped[str] = mapped_column(sa.Text)
    event_type: Mapped[str] = mapped_column(sa.Text)
    payload_sha256: Mapped[str] = mapped_column(sa.Text)
    event_created_at: Mapped[datetime | None] = mapped_column(default=None)
    received_at: Mapped[datetime] = mapped_column(default=_now)
    result: Mapped[str] = mapped_column(sa.Text, default="")


class PlanUsage(Base):
    """One review counted against a tenant's monthly plan limit."""

    __tablename__ = "plan_usage"
    __table_args__ = (sa.Index("ix_plan_usage_tenant_period", "tenant_id", "period"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(sa.ForeignKey("tenants.id", ondelete="CASCADE"))
    review_job_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, unique=True)
    repository_id: Mapped[int] = mapped_column(sa.Integer)
    period: Mapped[str] = mapped_column(sa.Text)  # YYYY-MM (UTC)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class RefundOwed(Base):
    """A charge Ido must refund (e.g. a duplicate subscription it cancelled). Stays open,
    visible to the team's admins and to operators, until an operator marks it handled."""

    __tablename__ = "billing_refunds"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(sa.ForeignKey("tenants.id"), index=True)
    subscription_id: Mapped[int] = mapped_column(sa.ForeignKey("subscriptions.id"))
    provider: Mapped[str] = mapped_column(sa.Text)
    reason: Mapped[str] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    handled_at: Mapped[datetime | None] = mapped_column(default=None)
    handled_by: Mapped[str | None] = mapped_column(sa.Text, default=None)
    note: Mapped[str] = mapped_column(sa.Text, default="")
