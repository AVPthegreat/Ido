"""reviews: partial expression index on the open proof states (ido.proof)

Every Ido worker sweeps proof jobs that can no longer finish
(ido.proof.jobs.sweep_stale_proofs) every IDO_PROOF_SWEEP_SECONDS. Its query
filters reviews on the proof state inside the `models` JSON. Without an index
that is a full scan of `reviews` per worker per sweep. This partial index
holds only the rows still open (queued, running, enqueue_failed, swept): a
handful at any time, so it is tiny and the sweep is an index scan.

The indexed expression and predicate are, verbatim, what
ido.proof.jobs.proof_state_sql / _state_filter put in the sweep query (a
planner only uses an expression index for the same expression).

Postgres: CREATE INDEX CONCURRENTLY (no write lock on `reviews`; safe while
the API serves traffic), outside the migration transaction. If an earlier
attempt left an INVALID index (a cancelled CONCURRENTLY build), it is
dropped and rebuilt. SQLite (tests, local dev): a plain CREATE INDEX with
json_extract.

Revision ID: proof_0002
Revises: proof_0001
Create Date: 2026-12-06

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "proof_0002"
down_revision: Union[str, None] = "proof_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "ix_reviews_proof_open"
STATES = "'queued', 'running', 'enqueue_failed', 'swept'"
PG_EXPR = "(models #>> '{proof,state}')"
SQLITE_EXPR = "json_extract(models, '$.proof.state')"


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
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON reviews ({PG_EXPR}) "
                f"WHERE {PG_EXPR} IN ({STATES})"
            )
    else:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {INDEX} ON reviews ({SQLITE_EXPR}) "
            f"WHERE {SQLITE_EXPR} IN ({STATES})"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    else:
        op.execute(f"DROP INDEX IF EXISTS {INDEX}")
