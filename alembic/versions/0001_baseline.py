"""baseline: empty schema, alembic plumbing proven

Revision ID: 0001
Revises:
Create Date: 2026-10-07

Phase 0 skeleton migration. Tables arrive with Phase 1 models; this revision
exists so `alembic upgrade head` round-trips from day one.

"""

from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
