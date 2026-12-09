"""reviews: pre-post claim (status 'posting') under the one-review-per-head index

A forced `/ido review` and a webhook job on the same head could both post: the
unique index on (pull_request_id, commit_sha) WHERE status = 'posted' only fired
after both reviews had landed on GitHub. A review now CLAIMS its head before it
posts (status 'posting', committed first); the new unique index covers
'posting' and 'posted', so the second claim fails BEFORE any GitHub call.

Crash recovery: `reviews.claimed_at` records the claim. A 'posting' row older
than IDO_JOB_TIMEOUT_SECONDS belongs to a dead worker and may be reclaimed
(ido.review.poster.claim_post).

Additive: one nullable column (no rewrite) and one new index. The old
'posted'-only index is dropped only after the new one exists (it is a strict
subset of it). Postgres builds and drops CONCURRENTLY (no write lock on
`reviews`), outside the migration transaction; an INVALID leftover from a
cancelled build is rebuilt. SQLite (tests, local dev): plain statements.

Revision ID: review_0001
Revises: proof_0003
Create Date: 2026-12-09

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "review_0001"
down_revision: Union[str, None] = "proof_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW = "ix_reviews_post_claim_unique"
OLD = "ix_reviews_posted_unique"
COLS = "reviews (pull_request_id, commit_sha)"


def upgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("reviews")}
    if "claimed_at" not in columns:
        op.add_column("reviews", sa.Column("claimed_at", sa.DateTime(), nullable=True))
    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            invalid = bind.exec_driver_sql(
                "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                f"WHERE c.relname = '{NEW}' AND NOT i.indisvalid"
            ).first()
            if invalid is not None:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {NEW}")
            op.execute(
                f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {NEW} ON {COLS} "
                "WHERE status IN ('posted', 'posting')"
            )
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {OLD}")
    else:
        op.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {NEW} ON {COLS} "
            "WHERE status IN ('posted', 'posting')"
        )
        op.execute(f"DROP INDEX IF EXISTS {OLD}")


def downgrade() -> None:
    bind = op.get_bind()
    # an in-flight claim would block the old index only if a 'posted' twin exists;
    # a leftover claim is simply released
    op.execute("UPDATE reviews SET status = 'failed' WHERE status = 'posting'")
    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(
                f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {OLD} ON {COLS} "
                "WHERE status = 'posted'"
            )
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {NEW}")
    else:
        op.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {OLD} ON {COLS} WHERE status = 'posted'")
        op.execute(f"DROP INDEX IF EXISTS {NEW}")
    op.drop_column("reviews", "claimed_at")
