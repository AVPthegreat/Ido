"""human resolution workflow, API users/keys, installation status, append-only audit

Lane `human` (BR-007, BR-008, TR-001, TR-008, TR-009). Written against 0005;
the integrator chained it after static_0001 so the history is one line:
0005 -> core_0001 -> static_0001 -> human_0001.

Revision ID: human_0001
Revises: static_0001
Create Date: 2026-11-12

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "human_0001"
down_revision: Union[str, None] = "static_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

_APPEND_ONLY_FN = """
CREATE OR REPLACE FUNCTION ido_refuse_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'table % is append-only (% refused)', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.add_column(
        "installations",
        sa.Column("status", sa.Text, nullable=False, server_default="active"),
    )
    op.add_column("installations", sa.Column("last_event_at", sa.DateTime, nullable=True))
    op.add_column("installations", sa.Column("last_event", sa.Text, nullable=True))

    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("github_username", sa.Text, nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("allowed_repositories", JSON, nullable=True),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_users_github_username", "users", ["github_username"], unique=True)

    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("prefix", sa.Text, nullable=False),
        sa.Column("key_hash", sa.Text, nullable=False),
        sa.Column("scopes", JSON, nullable=False),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=True),
        sa.Column("last_used_at", sa.DateTime, nullable=True),
        sa.Column("revoked_at", sa.DateTime, nullable=True),
    )
    op.create_index("ix_api_keys_prefix", "api_keys", ["prefix"], unique=True)
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"])

    op.create_table(
        "resolutions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "finding_id",
            sa.Integer,
            sa.ForeignKey("findings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("resolution", sa.Text, nullable=False),
        sa.Column("previous_status", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("resolved_by", sa.Text, nullable=False),
        sa.Column("via", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_resolutions_finding_id", "resolutions", ["finding_id"])

    op.create_table(
        "finding_states",
        sa.Column(
            "finding_id",
            sa.Integer,
            sa.ForeignKey("findings.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column(
            "last_resolution_id",
            sa.Integer,
            sa.ForeignKey("resolutions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_finding_states_status", "finding_states", ["status"])

    # Spec index: audit_events.pull_request_id + timestamp. Our audit rows key
    # the PR through (entity_type, entity_id); index that pair with time.
    op.create_index(
        "ix_audit_events_entity_time",
        "audit_events",
        ["entity_type", "entity_id", "occurred_at"],
    )

    # TR-009 immutable-style audit: refuse UPDATE/DELETE at the database
    # level. A finding cascade-deleting its resolutions is refused too, which
    # is intended: evidence of a human decision is never silently dropped.
    if op.get_bind().dialect.name == "postgresql":
        op.execute(_APPEND_ONLY_FN)
        for table in ("audit_events", "resolutions"):
            op.execute(
                f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION ido_refuse_mutation()"
            )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in ("audit_events", "resolutions"):
            op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
        op.execute("DROP FUNCTION IF EXISTS ido_refuse_mutation()")
    op.drop_index("ix_audit_events_entity_time", table_name="audit_events")
    op.drop_table("finding_states")
    op.drop_table("resolutions")
    op.drop_table("api_keys")
    op.drop_table("users")
    op.drop_column("installations", "last_event")
    op.drop_column("installations", "last_event_at")
    op.drop_column("installations", "status")
