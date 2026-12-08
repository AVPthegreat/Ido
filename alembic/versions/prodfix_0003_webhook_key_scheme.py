"""prodfix: each webhook key verifies exactly ONE signature scheme

Adds prodfix_webhook_keys.scheme ("ido" | "sentry"). Before this, one secret
checked both X-Ido-Signature and Sentry-Hook-Signature, so a Sentry client
secret (readable by anyone with access to the Sentry integration) could sign
Ido-scheme deliveries and pass the trusted_origin merge gate.

Existing rows become "sentry": the scheme that can never auto-merge and
never verifies X-Ido-Signature (fail closed; their secret may be a Sentry
client secret). A generic sender that used such a key must get a new
Ido-scheme key: `ido prodfix keys rotate <owner/name> --scheme ido`.
ADD COLUMN with a constant default: no table rewrite on PostgreSQL 11+.

Revision ID: prodfix_0003
Revises: prodfix_0002
Create Date: 2026-12-06

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "prodfix_0003"
down_revision: Union[str, Sequence[str], None] = "prodfix_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "prodfix_webhook_keys",
        sa.Column("scheme", sa.Text, nullable=False, server_default="sentry"),
    )


def downgrade() -> None:
    op.drop_column("prodfix_webhook_keys", "scheme")
