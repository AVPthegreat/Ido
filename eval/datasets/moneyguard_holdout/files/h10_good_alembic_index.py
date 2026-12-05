"""index orders by status

Revision ID: 5d6e7f8091a2
Revises: 4c5d6e7f8091
"""

from alembic import op

revision = "5d6e7f8091a2"
down_revision = "4c5d6e7f8091"


def upgrade() -> None:
    op.create_index("ix_orders_status", "orders", ["status"])


def downgrade() -> None:
    op.drop_index("ix_orders_status", table_name="orders")
