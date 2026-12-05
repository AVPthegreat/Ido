"""rename name to full_name

Revision ID: 9a8b7c6d5e4f
Revises: 8f7e6d5c4b3a
"""

from alembic import op

revision = "9a8b7c6d5e4f"
down_revision = "8f7e6d5c4b3a"


def upgrade() -> None:
    op.alter_column("customers", "name", new_column_name="full_name")


def downgrade() -> None:
    op.alter_column("customers", "full_name", new_column_name="name")
