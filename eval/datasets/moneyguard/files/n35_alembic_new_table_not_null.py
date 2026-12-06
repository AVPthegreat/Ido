"""ledger table (new in this PR)"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.create_table("ledger", sa.Column("id", sa.Integer, primary_key=True))
    op.add_column("ledger", sa.Column("amount", sa.Numeric(12, 2), nullable=False))
    op.alter_column("ledger", "id", nullable=False)


def downgrade():
    op.drop_table("ledger")
