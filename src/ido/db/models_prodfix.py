"""Production incidents: one row per distinct production error (src/ido/prodfix).

A row is keyed by (repository_full_name, fingerprint): a repeat of the same
error only bumps `occurrences`, so one error never opens two fix PRs. The row
carries the whole evidence trail (mapped frames, suspect commit, proof runs,
confidence signals, merge decision) so the PR comment, the audit log and the
dashboard all read the same numbers.

Status:
  received -> diagnosing -> pr_open -> merged
                         |-> needs_human (PR open, auto-merge blocked; reasons in `decision`)
                         |-> failed      (no PR: no frame mapped, no valid fix, ...)
  received -> rate_limited (over the per-repo daily cap: recorded, not worked on)
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ido.db.base import Base

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class IncidentStatus(enum.StrEnum):
    received = "received"
    rate_limited = "rate_limited"
    diagnosing = "diagnosing"
    pr_open = "pr_open"  # PR opened, merge check waiting for CI
    needs_human = "needs_human"
    merged = "merged"
    failed = "failed"


class ProductionIncident(Base):
    __tablename__ = "production_incidents"
    __table_args__ = (
        sa.UniqueConstraint(
            "repository_full_name", "fingerprint", name="uq_production_incidents_fingerprint"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    external_key: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)  # PF-XXXXX
    repository_full_name: Mapped[str] = mapped_column(sa.Text, index=True)
    fingerprint: Mapped[str] = mapped_column(sa.Text)
    source: Mapped[str] = mapped_column(sa.Text, default="generic")  # sentry | generic
    error_type: Mapped[str] = mapped_column(sa.Text, default="")
    message: Mapped[str] = mapped_column(sa.Text, default="")
    release_sha: Mapped[str] = mapped_column(sa.Text, default="")
    environment: Mapped[str] = mapped_column(sa.Text, default="")
    frames: Mapped[list] = mapped_column(JSONVariant, default=list)
    occurrences: Mapped[int] = mapped_column(sa.Integer, default=1)
    status: Mapped[str] = mapped_column(sa.Text, default=IncidentStatus.received.value, index=True)
    # diagnosis + proof + score + merge decision (the evidence trail)
    evidence: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    confidence: Mapped[float | None] = mapped_column(sa.Float, default=None)
    decision: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    base_sha: Mapped[str] = mapped_column(sa.Text, default="")
    branch: Mapped[str] = mapped_column(sa.Text, default="")
    fix_commit_sha: Mapped[str] = mapped_column(sa.Text, default="")
    fix_pr_number: Mapped[int | None] = mapped_column(sa.Integer, default=None)
    merge_sha: Mapped[str] = mapped_column(sa.Text, default="")
    revert_branch: Mapped[str] = mapped_column(sa.Text, default="")
    error: Mapped[str | None] = mapped_column(sa.Text, default=None)
    pr_opened_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=_now, server_default=sa.func.now())
    last_seen_at: Mapped[datetime] = mapped_column(default=_now, server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(
        default=_now, server_default=sa.func.now(), onupdate=_now
    )


class ProdfixWebhookKey(Base):
    """One signing secret per repository and scheme (docs/prodfix.md "Intake").

    The sender posts to /api/webhooks/errors/<key_id>; the repository a
    delivery is about comes from THIS row, never from the body. The secret
    itself is stored encrypted (Fernet, key derived from
    IDO_PRODFIX_SECRETS_KEY; HMAC needs the raw secret, so it cannot be a
    one-way hash like API keys). `expires_at` set = revoked or rotated out
    (a rotation may leave the old secret valid for a short grace period).
    """

    __tablename__ = "prodfix_webhook_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    key_id: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)  # pfk_xxxxxxxxxxxx
    repository_full_name: Mapped[str] = mapped_column(sa.Text, index=True)
    installation_id: Mapped[int] = mapped_column(sa.Integer, index=True)  # installations.id
    # the ONE signature scheme this key verifies: "ido" (X-Ido-Signature, a
    # secret Ido generated; the only scheme that can lead to an auto-merge)
    # or "sentry" (Sentry-Hook-Signature, the integration's client secret;
    # PR only). Unset = "sentry", the scheme that can never auto-merge.
    scheme: Mapped[str] = mapped_column(sa.Text, default="sentry", server_default="sentry")
    secret_encrypted: Mapped[str] = mapped_column(sa.Text)
    created_by: Mapped[str] = mapped_column(sa.Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=_now, server_default=sa.func.now())
    expires_at: Mapped[datetime | None] = mapped_column(default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(default=None)


class ProdfixKillSwitch(Base):
    """Live auto-merge kill switch, read on EVERY merge decision.

    scope "global" stops every auto-merge; scope "owner/name" one repository.
    The env var IDO_PRODFIX_KILL_SWITCH is an additional hard off.
    """

    __tablename__ = "prodfix_kill_switches"

    scope: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    engaged: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    reason: Mapped[str] = mapped_column(sa.Text, default="")
    updated_by: Mapped[str] = mapped_column(sa.Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        default=_now, server_default=sa.func.now(), onupdate=_now
    )
