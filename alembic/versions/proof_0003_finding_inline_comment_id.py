"""findings.inline_comment_id: the GitHub id of a finding's own inline comment

Recorded right after a review is posted, so the deferred proof job edits each
finding's comment by id instead of reading a finding key back out of comment
text (which includes model text). One nullable column, no backfill: NULL
(older reviews, or a listing that did not match what was posted) falls back
to the comment footer. Safe to run while the API serves traffic (nullable
ADD COLUMN, no rewrite).

Revision ID: proof_0003
Revises: prodfix_0004
Create Date: 2026-12-06

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "proof_0003"
down_revision: Union[str, None] = "prodfix_0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("findings", sa.Column("inline_comment_id", sa.BigInteger, nullable=True))


def downgrade() -> None:
    op.drop_column("findings", "inline_comment_id")
