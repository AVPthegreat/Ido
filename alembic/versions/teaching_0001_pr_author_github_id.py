"""pull_requests.author_github_id: the PR author's GitHub account id (teaching mode)

One nullable column, no backfill: rows ingested before this revision keep
NULL until their PR's next webhook fills it, and the teaching faculty view's
"own pull requests" (a student key) excludes rows whose author id is unknown.
Safe to run while the API serves traffic (a nullable ADD COLUMN, no rewrite).

Revision ID: teaching_0001
Revises: oauth_0001
Create Date: 2026-11-15

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "teaching_0001"
down_revision: Union[str, None] = "oauth_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("pull_requests", sa.Column("author_github_id", sa.BigInteger, nullable=True))


def downgrade() -> None:
    op.drop_column("pull_requests", "author_github_id")
