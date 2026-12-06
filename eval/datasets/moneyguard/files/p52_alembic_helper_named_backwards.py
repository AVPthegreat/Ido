"""drop the old amount column

Revision ID: 0012
"""
from alembic import op


def backwards():
    op.drop_column("orders", "amount")


def upgrade():
    backwards()


def downgrade():
    pass
