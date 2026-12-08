"""reset orders.email (round 3: drop and re-add in the same upgrade)"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"


def upgrade():
    op.drop_column("orders", "email")
    op.add_column("orders", sa.Column("email", sa.String(320)))


def downgrade():
    pass
