"""llm_spend table (lane core: enforced cost caps, BR-009)

Revision ID: core_0001
Revises: 0005
Create Date: 2026-11-12

Independent of other lanes' migrations: down_revision is main's head (0005).
The integrator chains parallel lane revisions.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "core_0001"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "llm_spend",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column(
            "review_job_id",
            sa.Uuid,
            sa.ForeignKey("review_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("fix_request_id", sa.Text, nullable=True),
        sa.Column("installation_id", sa.Integer, nullable=True),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("prompt_tokens", sa.Integer, nullable=False),
        sa.Column("completion_tokens", sa.Integer, nullable=False),
        sa.Column("cost_usd", sa.Float, nullable=False),
        sa.Column("latency_ms", sa.Float, nullable=False),
        sa.Column("cached", sa.Boolean, nullable=False),
        sa.Column("degraded", sa.Boolean, nullable=False),
    )
    op.create_index("ix_llm_spend_created_at", "llm_spend", ["created_at"])
    op.create_index("ix_llm_spend_review_job_id", "llm_spend", ["review_job_id"])
    op.create_index("ix_llm_spend_installation_id", "llm_spend", ["installation_id"])


def downgrade() -> None:
    op.drop_table("llm_spend")
