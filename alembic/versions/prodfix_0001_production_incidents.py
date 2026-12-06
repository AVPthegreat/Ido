"""production_incidents: production error -> fix PR -> guarded auto-merge

One new table, no change to existing ones. Safe to run while the API serves
traffic (CREATE TABLE only). The feature stays off until IDO_PRODFIX_ENABLED.

Revision ID: prodfix_0001
Revises: billing_0001
Create Date: 2026-12-06

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "prodfix_0001"
down_revision: Union[str, None] = "billing_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "production_incidents",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("external_key", sa.Text, nullable=False),
        sa.Column("repository_full_name", sa.Text, nullable=False),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False, server_default="generic"),
        sa.Column("error_type", sa.Text, nullable=False, server_default=""),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
        sa.Column("release_sha", sa.Text, nullable=False, server_default=""),
        sa.Column("environment", sa.Text, nullable=False, server_default=""),
        sa.Column("frames", JSONVariant, nullable=False),
        sa.Column("occurrences", sa.Integer, nullable=False, server_default="1"),
        sa.Column("status", sa.Text, nullable=False, server_default="received"),
        sa.Column("evidence", JSONVariant, nullable=False),
        sa.Column("confidence", sa.Float, nullable=True),
        sa.Column("decision", JSONVariant, nullable=False),
        sa.Column("base_sha", sa.Text, nullable=False, server_default=""),
        sa.Column("branch", sa.Text, nullable=False, server_default=""),
        sa.Column("fix_commit_sha", sa.Text, nullable=False, server_default=""),
        sa.Column("fix_pr_number", sa.Integer, nullable=True),
        sa.Column("merge_sha", sa.Text, nullable=False, server_default=""),
        sa.Column("revert_branch", sa.Text, nullable=False, server_default=""),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("pr_opened_at", sa.DateTime, nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "repository_full_name", "fingerprint", name="uq_production_incidents_fingerprint"
        ),
    )
    op.create_index(
        "ix_production_incidents_external_key",
        "production_incidents",
        ["external_key"],
        unique=True,
    )
    op.create_index(
        "ix_production_incidents_repository_full_name",
        "production_incidents",
        ["repository_full_name"],
    )
    op.create_index("ix_production_incidents_status", "production_incidents", ["status"])


def downgrade() -> None:
    op.drop_index("ix_production_incidents_status", table_name="production_incidents")
    op.drop_index("ix_production_incidents_repository_full_name", table_name="production_incidents")
    op.drop_index("ix_production_incidents_external_key", table_name="production_incidents")
    op.drop_table("production_incidents")
