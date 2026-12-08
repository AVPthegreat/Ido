"""prodfix: per-repository webhook keys + live kill switch

Two new tables, no change to existing ones (CREATE TABLE only, safe while
the API serves traffic). Also merges the prodfix and proof heads, which both
branched from billing_0001.

  prodfix_webhook_keys   one encrypted signing secret per repository; the
                         intake derives the repository from the key, never
                         from the body
  prodfix_kill_switches  scope "global" or "owner/name"; read on every
                         merge decision

Revision ID: prodfix_0002
Revises: prodfix_0001, proof_0001
Create Date: 2026-12-06

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "prodfix_0002"
down_revision: Union[str, Sequence[str], None] = ("prodfix_0001", "proof_0001")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "prodfix_webhook_keys",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("key_id", sa.Text, nullable=False),
        sa.Column("repository_full_name", sa.Text, nullable=False),
        sa.Column("installation_id", sa.Integer, nullable=False),
        sa.Column("secret_encrypted", sa.Text, nullable=False),
        sa.Column("created_by", sa.Text, nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime, nullable=True),
        sa.Column("last_used_at", sa.DateTime, nullable=True),
    )
    op.create_index(
        "ix_prodfix_webhook_keys_key_id", "prodfix_webhook_keys", ["key_id"], unique=True
    )
    op.create_index(
        "ix_prodfix_webhook_keys_repository_full_name",
        "prodfix_webhook_keys",
        ["repository_full_name"],
    )
    op.create_index(
        "ix_prodfix_webhook_keys_installation_id", "prodfix_webhook_keys", ["installation_id"]
    )
    op.create_table(
        "prodfix_kill_switches",
        sa.Column("scope", sa.Text, primary_key=True),
        sa.Column("engaged", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("reason", sa.Text, nullable=False, server_default=""),
        sa.Column("updated_by", sa.Text, nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("prodfix_kill_switches")
    op.drop_index("ix_prodfix_webhook_keys_installation_id", table_name="prodfix_webhook_keys")
    op.drop_index("ix_prodfix_webhook_keys_repository_full_name", table_name="prodfix_webhook_keys")
    op.drop_index("ix_prodfix_webhook_keys_key_id", table_name="prodfix_webhook_keys")
    op.drop_table("prodfix_webhook_keys")
