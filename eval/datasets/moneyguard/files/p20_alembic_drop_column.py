"""drop legacy wallet balance

Revision ID: 7c1d2e3f4a5b
Revises: 6b0c1d2e3f4a
"""

import sqlalchemy as sa
from alembic import op

revision = "7c1d2e3f4a5b"
down_revision = "6b0c1d2e3f4a"


def upgrade() -> None:
    op.drop_column("users", "legacy_wallet_balance")


def downgrade() -> None:
    op.add_column("users", sa.Column("legacy_wallet_balance", sa.Numeric(12, 2), nullable=True))
