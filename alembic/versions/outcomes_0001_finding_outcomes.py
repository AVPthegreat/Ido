"""finding_outcomes: what happened to each posted finding (acceptance tracking)

A new table only: no existing row is changed. Findings posted before this
revision have no row, which reads as "open" until the next push of their pull
request observes them (the flagged lines are then read at the commit the
finding was posted on). Safe to run while the API serves traffic.

Revision ID: outcomes_0001
Revises: human_0001
Create Date: 2026-11-15

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "outcomes_0001"
down_revision: Union[str, None] = "human_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "finding_outcomes",
        sa.Column(
            "finding_id",
            sa.Integer,
            sa.ForeignKey("findings.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("outcome", sa.Text, nullable=False, server_default="open"),
        sa.Column("anchor_text", sa.Text, nullable=True),
        sa.Column("reason", sa.Text, nullable=False, server_default=""),
        sa.Column("detail", JSON, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("observed_sha", sa.Text, nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_finding_outcomes_outcome", "finding_outcomes", ["outcome"])


def downgrade() -> None:
    op.drop_index("ix_finding_outcomes_outcome", table_name="finding_outcomes")
    op.drop_table("finding_outcomes")
