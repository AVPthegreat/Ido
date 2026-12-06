"""add currency to orders

Revision ID: 4c5d6e7f8091
Revises: 3b4c5d6e7f80
"""

import sqlalchemy as sa
from alembic import op

revision = "4c5d6e7f8091"
down_revision = "3b4c5d6e7f80"


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("currency", sa.String(3), nullable=False, server_default="INR"),
    )
    op.add_column("orders", sa.Column("coupon_code", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("orders", "coupon_code")
    op.drop_column("orders", "currency")
