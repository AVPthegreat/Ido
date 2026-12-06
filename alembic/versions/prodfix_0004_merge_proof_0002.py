"""prodfix + proof: join the two migration branches (no schema change)

prodfix_0003 (webhook key scheme) and proof_0002 (ix_reviews_proof_open)
were written on separate branches, both after the prodfix_0002 / proof_0001
join. This revision only makes them one head again, so `alembic upgrade
head` applies both. A database at either one upgrades to here by applying
the other.

Revision ID: prodfix_0004
Revises: prodfix_0003, proof_0002
Create Date: 2026-12-06

"""

from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "prodfix_0004"
down_revision: Union[str, Sequence[str], None] = ("prodfix_0003", "proof_0002")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
