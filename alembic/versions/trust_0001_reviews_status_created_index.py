"""reviews: (status, created_at) index for the Trust page window scan

GET /api/v1/stats/trust (ido.api.v1.trust) reads the posted reviews created
in the last N days (`status = 'posted' AND created_at >= window_start`) four
times per request. Without an index that is a full scan of `reviews`. Purely
additive: one new index, no column or data change.

Postgres: CREATE INDEX CONCURRENTLY (no write lock on `reviews`; safe while
the API serves traffic), outside the migration transaction, like proof_0002.
An INVALID index left by a cancelled CONCURRENTLY build is dropped and
rebuilt. SQLite (tests, local dev): a plain CREATE INDEX.

Revision ID: trust_0001
Revises: proof_0003
Create Date: 2026-12-09

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "trust_0001"
down_revision: Union[str, None] = "proof_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "ix_reviews_status_created"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            invalid = bind.exec_driver_sql(
                "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                f"WHERE c.relname = '{INDEX}' AND NOT i.indisvalid"
            ).first()
            if invalid is not None:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON reviews (status, created_at)"
            )
    else:
        op.execute(f"CREATE INDEX IF NOT EXISTS {INDEX} ON reviews (status, created_at)")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    else:
        op.execute(f"DROP INDEX IF EXISTS {INDEX}")
