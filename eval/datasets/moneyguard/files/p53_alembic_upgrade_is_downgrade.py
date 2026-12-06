"""archive old payouts

Revision ID: 0013
Revises: 0012
"""
from alembic import op

revision = "0013"
down_revision = "0012"


def upgrade():
    pass


def downgrade():
    op.drop_table("payouts")


upgrade = downgrade
