"""Self-serve teams, plans and billing: tenants, tenant_members, tenant_invites, plans,
subscriptions, billing_events, billing_refunds, plan_usage (docs/billing.md).

Chained after teaching_0001 (main's head after PR #23).

Revision ID: billing_0001
Revises: teaching_0001
Create Date: 2026-11-15

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "billing_0001"
down_revision: Union[str, None] = "teaching_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")

# Plans are rows, not code: change a limit or a displayed price with an UPDATE.
# The amount actually charged is the provider's plan/price (docs/billing.md).
SEED_PLANS = [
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


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("installation_id", sa.Integer, sa.ForeignKey("installations.id"), nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("github_account_id", sa.BigInteger, nullable=True),
        sa.Column("status", sa.Text, nullable=False, server_default="active"),
        sa.Column("created_by_github_id", sa.BigInteger, nullable=True),
        sa.Column("covered_repository_ids", JSONVariant, nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_tenants_installation_id", "tenants", ["installation_id"], unique=True)
    op.create_index(
        "ix_tenants_github_account_id", "tenants", ["github_account_id"], unique=True
    )

    op.create_table(
        "tenant_members",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("role", sa.Text, nullable=False, server_default="member"),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "user_id"),
    )
    op.create_index("ix_tenant_members_tenant_id", "tenant_members", ["tenant_id"])
    op.create_index("ix_tenant_members_user_id", "tenant_members", ["user_id"])

    op.create_table(
        "tenant_invites",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("github_login", sa.Text, nullable=False),
        sa.Column("github_id", sa.BigInteger, nullable=False),
        sa.Column("role", sa.Text, nullable=False, server_default="member"),
        sa.Column(
            "invited_by_user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("accepted_at", sa.DateTime, nullable=True),
        sa.Column(
            "accepted_user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("revoked_at", sa.DateTime, nullable=True),
        sa.Column(
            "needs_confirmation", sa.Boolean, nullable=False, server_default=sa.false()
        ),
    )
    op.create_index("ix_tenant_invites_tenant_id", "tenant_invites", ["tenant_id"])
    op.create_index("ix_tenant_invites_github_id", "tenant_invites", ["github_id"])

    plans = op.create_table(
        "plans",
        sa.Column("code", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("reviews_per_month", sa.Integer, nullable=False),
        sa.Column("max_repositories", sa.Integer, nullable=True),
        sa.Column("per_seat", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("price_inr_paise", sa.Integer, nullable=False, server_default="0"),
        sa.Column("price_usd_cents", sa.Integer, nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
    )
    op.bulk_insert(plans, SEED_PLANS)

    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("provider", sa.Text, nullable=False),
        sa.Column("plan_code", sa.Text, sa.ForeignKey("plans.code"), nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("seats", sa.Integer, nullable=False, server_default="1"),
        sa.Column("currency", sa.Text, nullable=False),
        sa.Column("provider_subscription_id", sa.Text, nullable=True),
        sa.Column("provider_checkout_id", sa.Text, nullable=True),
        sa.Column("provider_customer_id", sa.Text, nullable=True),
        sa.Column("provider_item_id", sa.Text, nullable=True),
        sa.Column("checkout_url", sa.Text, nullable=True),
        sa.Column("current_period_end", sa.DateTime, nullable=True),
        sa.Column("past_due_since", sa.DateTime, nullable=True),
        sa.Column("cancel_at_period_end", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("last_event_at", sa.DateTime, nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_subscriptions_tenant_id", "subscriptions", ["tenant_id"])
    op.create_index(
        "ix_subscriptions_provider_subscription_id",
        "subscriptions",
        ["provider_subscription_id"],
        unique=True,
    )
    op.create_index(
        "ix_subscriptions_provider_checkout_id",
        "subscriptions",
        ["provider_checkout_id"],
        unique=True,
    )

    op.create_table(
        "billing_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("provider", sa.Text, nullable=False),
        sa.Column("event_id", sa.Text, nullable=False),
        sa.Column("event_type", sa.Text, nullable=False),
        sa.Column("payload_sha256", sa.Text, nullable=False),
        sa.Column("event_created_at", sa.DateTime, nullable=True),
        sa.Column("received_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("result", sa.Text, nullable=False, server_default=""),
        sa.UniqueConstraint("provider", "event_id"),
        sa.UniqueConstraint("provider", "payload_sha256"),
    )

    op.create_table(
        "billing_refunds",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column(
            "subscription_id", sa.Integer, sa.ForeignKey("subscriptions.id"), nullable=False
        ),
        sa.Column("provider", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("handled_at", sa.DateTime, nullable=True),
        sa.Column("handled_by", sa.Text, nullable=True),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_billing_refunds_tenant_id", "billing_refunds", ["tenant_id"])

    op.create_table(
        "plan_usage",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("review_job_id", sa.Uuid, nullable=False, unique=True),
        sa.Column("repository_id", sa.Integer, nullable=False),
        sa.Column("period", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_plan_usage_tenant_period", "plan_usage", ["tenant_id", "period"])


def downgrade() -> None:
    op.drop_index("ix_plan_usage_tenant_period", table_name="plan_usage")
    op.drop_table("plan_usage")
    op.drop_index("ix_billing_refunds_tenant_id", table_name="billing_refunds")
    op.drop_table("billing_refunds")
    op.drop_table("billing_events")
    op.drop_index("ix_subscriptions_provider_checkout_id", table_name="subscriptions")
    op.drop_index("ix_subscriptions_provider_subscription_id", table_name="subscriptions")
    op.drop_index("ix_subscriptions_tenant_id", table_name="subscriptions")
    op.drop_table("subscriptions")
    op.drop_table("plans")
    op.drop_index("ix_tenant_invites_github_id", table_name="tenant_invites")
    op.drop_index("ix_tenant_invites_tenant_id", table_name="tenant_invites")
    op.drop_table("tenant_invites")
    op.drop_index("ix_tenant_members_user_id", table_name="tenant_members")
    op.drop_index("ix_tenant_members_tenant_id", table_name="tenant_members")
    op.drop_table("tenant_members")
    op.drop_index("ix_tenants_github_account_id", table_name="tenants")
    op.drop_index("ix_tenants_installation_id", table_name="tenants")
    op.drop_table("tenants")
