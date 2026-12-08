"""drop orders.tmp_flag again (0001 of this same PR added it, never deployed)"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.drop_column("orders", "tmp_flag")


def downgrade():
    op.add_column("orders", sa.Column("tmp_flag", sa.Boolean(), nullable=True))
