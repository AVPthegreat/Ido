"""add referral code

Revision ID: 3b4c5d6e7f80
Revises: 2a3b4c5d6e7f
"""

import sqlalchemy as sa
from alembic import op

revision = "3b4c5d6e7f80"
down_revision = "2a3b4c5d6e7f"


def upgrade() -> None:
    op.add_column("users", sa.Column("referral_code", sa.String(16), nullable=True))
    op.create_table(
        "referrals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(16), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("referrals")
    op.drop_column("users", "referral_code")
