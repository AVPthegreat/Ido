"""fix_requests table (Phase 5 safe one-click fix workflow)

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-20

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "fix_requests",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("external_key", sa.Text, nullable=False),
        sa.Column(
            "finding_id",
            sa.Integer,
            sa.ForeignKey("findings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("requested_by_login", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("preview_diff", sa.Text, nullable=False),
        sa.Column("validation", JSONB, nullable=False, server_default="{}"),
        sa.Column("base_sha", sa.Text, nullable=False),
        sa.Column("branch", sa.Text, nullable=False),
        sa.Column("fix_pr_number", sa.Integer, nullable=True),
        sa.Column("comment_id", sa.BigInteger, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("expires_at", sa.DateTime, nullable=True),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_fix_requests_external_key", "fix_requests", ["external_key"], unique=True)
    op.create_index("ix_fix_requests_finding_id", "fix_requests", ["finding_id"])
    op.create_index("ix_fix_requests_status", "fix_requests", ["status"])


def downgrade() -> None:
    op.drop_table("fix_requests")
