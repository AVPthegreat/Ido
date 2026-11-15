"""Human-in-the-loop + API access tables (BR-007, BR-008, TR-001, TR-008, TR-009).

Kept in their own module so the lane that owns them never collides with the
pipeline tables in `models.py`. Registered on the same `Base` (models.py
imports this module at the bottom, so `import ido.db.models` sees them).

Design:
  - `resolutions` is the append-only log of every human decision on a
    finding (the spec's `resolutions` table). Rows are never updated or
    deleted (ORM guard below + a Postgres trigger in the migration).
  - `finding_states` is the current-state projection of that log, one row
    per finding that a human has touched (no row = OPEN). It exists so the
    dashboard can filter and count by status without a window query.
  - `users` + `api_keys` back the versioned API's auth: keys are stored as
    a SHA-256 hash of a 256-bit random token (the plaintext is shown once).
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from ido.db.base import Base

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")


def _now() -> datetime:
    return datetime.now(UTC)


class Role(enum.StrEnum):
    """RBAC roles from the spec's Security Design section."""

    repo_admin = "REPO_ADMIN"
    reviewer = "REVIEWER"
    viewer = "VIEWER"


class Scope(enum.StrEnum):
    read = "read"  # list/get repositories, PRs, findings, audit, metrics
    resolve = "resolve"  # resolve/dismiss/false-positive/reopen findings, reanalyze
    admin = "admin"  # installation callback, user/key administration


ROLE_SCOPES: dict[str, frozenset[str]] = {
    Role.viewer.value: frozenset({Scope.read.value}),
    Role.reviewer.value: frozenset({Scope.read.value, Scope.resolve.value}),
    Role.repo_admin.value: frozenset({Scope.read.value, Scope.resolve.value, Scope.admin.value}),
}


class ResolutionAction(enum.StrEnum):
    """What a human did. REOPENED returns the finding to OPEN."""

    resolved = "RESOLVED"
    dismissed = "DISMISSED"
    false_positive = "FALSE_POSITIVE"
    reopened = "REOPENED"


class FindingStatus(enum.StrEnum):
    open = "OPEN"
    resolved = "RESOLVED"
    dismissed = "DISMISSED"
    false_positive = "FALSE_POSITIVE"


class User(Base):
    __tablename__ = "users"
    # GitHub logins are case-insensitive: "Alice" and "alice" are one person.
    __table_args__ = (
        sa.Index(
            "ix_users_github_username_lower", sa.func.lower(sa.text("github_username")), unique=True
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    github_username: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)
    role: Mapped[str] = mapped_column(sa.Text, default=Role.viewer.value)
    # None = every repository; otherwise a list of "owner/name" strings.
    allowed_repositories: Mapped[list | None] = mapped_column(JSONVariant, default=None)
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    # GitHub's numeric account id, bound on the first "Sign in with GitHub".
    # Logins can be renamed and then re-registered by someone else; the id
    # cannot, so after binding a different account with the same login is refused.
    github_id: Mapped[int | None] = mapped_column(
        sa.BigInteger, unique=True, index=True, default=None
    )


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(sa.Text, default="")
    prefix: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)  # public lookup id
    key_hash: Mapped[str] = mapped_column(sa.Text)  # sha256 hex of the full token
    scopes: Mapped[list] = mapped_column(JSONVariant, default=list)
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    expires_at: Mapped[datetime | None] = mapped_column(default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(default=None)


class OAuthLogin(Base):
    """One "Sign in with GitHub" attempt (src/ido/api/v1/oauth.py).

    Only hashes of the secrets are kept (state, browser nonce, one-time
    exchange code); the PKCE verifier is cleared once the callback used it.
    Rows are single-use: `callback_at` and `exchanged_at` are set with a
    conditional UPDATE so a replayed state or code is refused.
    """

    __tablename__ = "oauth_logins"

    id: Mapped[int] = mapped_column(primary_key=True)
    state_hash: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)
    browser_hash: Mapped[str] = mapped_column(sa.Text)
    code_verifier: Mapped[str] = mapped_column(sa.Text, default="")
    # S256 of a random value the dashboard keeps in this tab's sessionStorage: the
    # one-time exchange code only works together with that value (login CSRF).
    exchange_binding: Mapped[str] = mapped_column(sa.Text, default="")
    created_at: Mapped[datetime] = mapped_column()
    expires_at: Mapped[datetime] = mapped_column()
    callback_at: Mapped[datetime | None] = mapped_column(default=None)
    user_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="CASCADE"), index=True, default=None
    )
    exchange_hash: Mapped[str | None] = mapped_column(
        sa.Text, unique=True, index=True, default=None
    )
    exchange_expires_at: Mapped[datetime | None] = mapped_column(default=None)
    exchanged_at: Mapped[datetime | None] = mapped_column(default=None)


class Resolution(Base):
    """Append-only human decision on one finding."""

    __tablename__ = "resolutions"

    id: Mapped[int] = mapped_column(primary_key=True)
    finding_id: Mapped[int] = mapped_column(
        sa.ForeignKey("findings.id", ondelete="CASCADE"), index=True
    )
    resolution: Mapped[str] = mapped_column(sa.Text)  # ResolutionAction value
    previous_status: Mapped[str] = mapped_column(sa.Text)  # FindingStatus before this row
    reason: Mapped[str] = mapped_column(sa.Text)
    resolved_by: Mapped[str] = mapped_column(sa.Text)  # user:<login>
    via: Mapped[str] = mapped_column(sa.Text, default="api")  # api | pr_comment
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())


class FindingState(Base):
    """Current status of a finding (projection of `resolutions`)."""

    __tablename__ = "finding_states"

    finding_id: Mapped[int] = mapped_column(
        sa.ForeignKey("findings.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(sa.Text, default=FindingStatus.open.value, index=True)
    last_resolution_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("resolutions.id", ondelete="SET NULL"), default=None
    )
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class AppendOnlyViolation(RuntimeError):
    """Raised when code tries to UPDATE or DELETE an append-only row."""


def _append_only_names() -> tuple[str, ...]:
    return ("audit_events", "resolutions")


@event.listens_for(Session, "before_flush")
def _guard_append_only(session: Session, flush_context: object, instances: object) -> None:
    """ORM-level immutability for audit events and resolutions (TR-009).

    The Postgres migration adds triggers for the same rule at the database
    level; this guard makes the rule hold on sqlite (tests, local runs) and
    fails fast with a clear error instead of a trigger exception.
    """
    names = _append_only_names()
    for obj in list(session.dirty) + list(session.deleted):
        table = getattr(obj, "__tablename__", None)
        if table not in names:
            continue
        if obj in session.deleted:
            raise AppendOnlyViolation(f"{table} rows are append-only (delete refused)")
        if session.is_modified(obj, include_collections=False):
            raise AppendOnlyViolation(f"{table} rows are append-only (update refused)")
