"""drop the wallet balance column

Revision ID: 0021
"""
from alembic import op

revision = "0021"
down_revision = "0020"


def upgrade():
    op.drop_column("wallets", "balance")


def downgrade():
    pass
