"""add invoice notes

Revision ID: 0022
"""
import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"


def upgrade():
    op.create_table("invoice_notes", sa.Column("id", sa.Integer, primary_key=True))


def downgrade():
    op.drop_table("invoice_notes")
