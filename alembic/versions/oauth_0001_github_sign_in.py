"""GitHub OAuth sign-in for the dashboard: oauth_logins + users.github_id + lower(login) unique

Chained after human_0001 (main's head when written). If another lane adds a
revision on human_0001 at the same time, the integrator chains them.

Revision ID: oauth_0001
Revises: human_0001
Create Date: 2026-11-15

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "oauth_0001"
down_revision: Union[str, None] = "human_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # GitHub logins are case-insensitive. Refuse to continue (with the names) if two
    # users differ only by case, instead of failing on the unique index below.
    dupes = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT lower(github_username) FROM users "
                "GROUP BY lower(github_username) HAVING count(*) > 1"
            )
        )
        .scalars()
        .all()
    )
    if dupes:
        raise RuntimeError(
            "users differ only by letter case: "
            + ", ".join(sorted(dupes))
            + ". Merge or rename them (ido users list), then run the migration again."
        )
    op.create_index(
        "ix_users_github_username_lower",
        "users",
        [sa.text("lower(github_username)")],
        unique=True,
    )
    op.add_column("users", sa.Column("github_id", sa.BigInteger, nullable=True))
    op.create_index("ix_users_github_id", "users", ["github_id"], unique=True)

    op.create_table(
        "oauth_logins",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("state_hash", sa.Text, nullable=False),
        sa.Column("browser_hash", sa.Text, nullable=False),
        sa.Column("code_verifier", sa.Text, nullable=False),
        sa.Column("exchange_binding", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("callback_at", sa.DateTime, nullable=True),
        sa.Column(
            "user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("exchange_hash", sa.Text, nullable=True),
        sa.Column("exchange_expires_at", sa.DateTime, nullable=True),
        sa.Column("exchanged_at", sa.DateTime, nullable=True),
    )
    op.create_index("ix_oauth_logins_state_hash", "oauth_logins", ["state_hash"], unique=True)
    op.create_index("ix_oauth_logins_exchange_hash", "oauth_logins", ["exchange_hash"], unique=True)
    op.create_index("ix_oauth_logins_user_id", "oauth_logins", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_oauth_logins_user_id", table_name="oauth_logins")
    op.drop_index("ix_oauth_logins_exchange_hash", table_name="oauth_logins")
    op.drop_index("ix_oauth_logins_state_hash", table_name="oauth_logins")
    op.drop_table("oauth_logins")
    op.drop_index("ix_users_github_id", table_name="users")
    op.drop_column("users", "github_id")
    op.drop_index("ix_users_github_username_lower", table_name="users")
