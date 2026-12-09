"""review + trust: join the two migration branches (no schema change)

review_0001 (pre-post claim, #47) and trust_0001 (reviews status/created_at
index, #46) were written on separate branches, both on proof_0003. This
revision only makes them one head again, so `alembic upgrade head` applies
both. A database at either one upgrades to here by applying the other.

Revision ID: demoday_0001
Revises: review_0001, trust_0001
Create Date: 2026-12-09

"""

from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "demoday_0001"
down_revision: Union[str, Sequence[str], None] = ("review_0001", "trust_0001")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
