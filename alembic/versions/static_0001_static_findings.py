"""static_findings table (lane static: Semgrep + CodeQL results)

Revision ID: static_0001
Revises: core_0001
Create Date: 2026-11-12

Chained after core_0001 by the integrator (originally down_revision = 0005);
so the history is one line.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "static_0001"
down_revision: Union[str, None] = "core_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONVariant = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "static_findings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "pull_request_id",
            sa.Integer,
            sa.ForeignKey("pull_requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "review_job_id",
            sa.Uuid,
            sa.ForeignKey("review_jobs.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "review_id",
            sa.Integer,
            sa.ForeignKey("reviews.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("commit_sha", sa.Text, nullable=False, server_default=""),
        sa.Column("tool", sa.Text, nullable=False),
        sa.Column("tool_version", sa.Text, nullable=False, server_default=""),
        sa.Column("rule_id", sa.Text, nullable=False),
        sa.Column("cwe", JSONVariant, nullable=False),
        sa.Column("severity", sa.Text, nullable=False),
        sa.Column("category", sa.Text, nullable=False),
        sa.Column("file_path", sa.Text, nullable=False),
        sa.Column("line_start", sa.Integer, nullable=False),
        sa.Column("line_end", sa.Integer, nullable=False),
        sa.Column("title", sa.Text, nullable=False, server_default=""),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
        sa.Column("evidence", JSONVariant, nullable=False),
        sa.Column("in_diff", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("finding_key", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_static_findings_pull_request_id", "static_findings", ["pull_request_id"])
    op.create_index("ix_static_findings_review_job_id", "static_findings", ["review_job_id"])


def downgrade() -> None:
    op.drop_index("ix_static_findings_review_job_id", table_name="static_findings")
    op.drop_index("ix_static_findings_pull_request_id", table_name="static_findings")
    op.drop_table("static_findings")
