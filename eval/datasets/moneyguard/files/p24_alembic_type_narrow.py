"""store amount as integer

Revision ID: 1f2e3d4c5b6a
Revises: 0e1d2c3b4a59
"""

import sqlalchemy as sa
from alembic import op

revision = "1f2e3d4c5b6a"
down_revision = "0e1d2c3b4a59"


def upgrade() -> None:
    op.alter_column(
        "orders",
        "amount",
        existing_type=sa.Numeric(12, 2),
        type_=sa.Integer(),
    )


def downgrade() -> None:
    op.alter_column("orders", "amount", existing_type=sa.Integer(), type_=sa.Numeric(12, 2))
