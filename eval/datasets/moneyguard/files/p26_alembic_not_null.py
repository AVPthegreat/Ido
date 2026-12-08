"""add tenant id to payments

Revision ID: 2a3b4c5d6e7f
Revises: 1f2e3d4c5b6a
"""

import sqlalchemy as sa
from alembic import op

revision = "2a3b4c5d6e7f"
down_revision = "1f2e3d4c5b6a"


def upgrade() -> None:
    op.add_column(
        "payments",
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("payments", "tenant_id")
