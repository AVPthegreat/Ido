"""findings.proof_status + findings.proof: proof-carrying findings (ido.proof)

Two nullable columns, no backfill: NULL means no proof was attempted (the
feature is off by default). proof_status is one of proven | not_proven |
error | skipped; proof holds the test code, the reproduce command and the
sandbox runner's output. Safe to run while the API serves traffic (nullable
ADD COLUMN, no rewrite).

Revision ID: proof_0001
Revises: billing_0001
Create Date: 2026-12-06

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "proof_0001"
down_revision: Union[str, None] = "billing_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column("findings", sa.Column("proof_status", sa.Text, nullable=True))
    op.add_column("findings", sa.Column("proof", JSON, nullable=True))
    op.create_index("ix_findings_proof_status", "findings", ["proof_status"])


def downgrade() -> None:
    op.drop_index("ix_findings_proof_status", table_name="findings")
    op.drop_column("findings", "proof")
    op.drop_column("findings", "proof_status")
