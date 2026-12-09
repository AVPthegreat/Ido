"""initial schema

Revision ID: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("email", sa.Text, nullable=False),
        sa.Column("legacy_wallet_balance", sa.Integer, nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_table("users")
