"""add orders.tmp_flag (first migration of this PR)"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = "0000"


def upgrade():
    op.add_column("orders", sa.Column("tmp_flag", sa.Boolean(), nullable=True))


def downgrade():
    op.drop_column("orders", "tmp_flag")
