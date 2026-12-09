"""SQLAlchemy 2.0 models — the Phase 0–1 core schema (plan Section 6).

Status/category columns are TEXT validated in Python (pydantic enums), not
native PG enums: altering PG enums later is painful, and app-level validation
gives the same guarantee. JSON columns render as JSONB on Postgres and plain
JSON on sqlite (tests) via the variant below.
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy import Numeric
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ido.db.base import Base

# JSONB on postgres, JSON elsewhere (sqlite in tests) — same Python behavior.
JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")
# BigInteger PKs don't autoincrement on sqlite; Integer does, and is fine for tests.
BigIntPK = sa.BigInteger().with_variant(sa.Integer, "sqlite")


def utcnow() -> datetime:
    return datetime.now(UTC)


class JobStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    dead = "dead"


class ReviewStatus(enum.StrEnum):
    draft = "draft"
    posting = "posting"  # claimed: this job is posting it right now (pre-post claim)
    posted = "posted"
    failed = "failed"
    skipped = "skipped"


class GateStatus(enum.StrEnum):
    pending = "pending"
    passed = "passed"
    rejected = "rejected"
    uncertain = "uncertain"


class CheckResult(enum.StrEnum):
    pass_ = "pass"
    fail = "fail"
    warn = "warn"
    skipped = "skipped"


class FindingCategory(enum.StrEnum):
    correctness = "correctness"
    security = "security"
    concurrency = "concurrency"
    performance = "performance"
    contract = "contract"
    tests = "tests"
    style = "style"


class FindingSeverity(enum.StrEnum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"


class Installation(Base):
    __tablename__ = "installations"

    id: Mapped[int] = mapped_column(primary_key=True)
    installation_id: Mapped[int] = mapped_column(sa.BigInteger, unique=True, index=True)
    account_login: Mapped[str] = mapped_column(sa.Text)
    account_type: Mapped[str] = mapped_column(sa.Text, default="Organization")
    # US-001 installation status: active | suspended | removed, plus the last
    # verified webhook seen for this installation ("webhook is confirmed active").
    status: Mapped[str] = mapped_column(sa.Text, default="active", server_default="active")
    last_event_at: Mapped[datetime | None] = mapped_column(default=None)
    last_event: Mapped[str | None] = mapped_column(sa.Text, default=None)
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=sa.func.now(), onupdate=utcnow)


class Repository(Base):
    __tablename__ = "repositories"
    __table_args__ = (sa.Index("ix_repositories_installation_id", "installation_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    github_repo_id: Mapped[int] = mapped_column(sa.BigInteger, unique=True, index=True)
    installation_id: Mapped[int] = mapped_column(
        sa.ForeignKey("installations.id", ondelete="CASCADE")
    )
    full_name: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)
    default_branch: Mapped[str] = mapped_column(sa.Text, default="main")
    is_active: Mapped[bool] = mapped_column(default=True)
    config: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=sa.func.now(), onupdate=utcnow)


class PullRequest(Base):
    __tablename__ = "pull_requests"
    __table_args__ = (sa.UniqueConstraint("repository_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    repository_id: Mapped[int] = mapped_column(
        sa.ForeignKey("repositories.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(sa.Integer)
    head_sha: Mapped[str] = mapped_column(sa.Text)
    base_sha: Mapped[str] = mapped_column(sa.Text, default="")
    head_ref: Mapped[str] = mapped_column(sa.Text, default="")
    base_ref: Mapped[str] = mapped_column(sa.Text, default="")
    state: Mapped[str] = mapped_column(sa.Text, default="open")
    author_login: Mapped[str] = mapped_column(sa.Text, default="")
    # GitHub numeric account id of the author (stable across renames); None for
    # rows ingested before teaching_0001 (the faculty view's "own PRs" excludes them)
    author_github_id: Mapped[int | None] = mapped_column(sa.BigInteger, default=None)
    title: Mapped[str] = mapped_column(sa.Text, default="")
    opened_at: Mapped[datetime | None] = mapped_column(default=None)
    updated_at: Mapped[datetime] = mapped_column(server_default=sa.func.now(), onupdate=utcnow)


class ReviewJob(Base):
    __tablename__ = "review_jobs"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    pull_request_id: Mapped[int] = mapped_column(
        sa.ForeignKey("pull_requests.id", ondelete="CASCADE"), index=True
    )
    trigger: Mapped[str] = mapped_column(sa.Text, default="webhook")  # webhook|manual|retry
    github_delivery_id: Mapped[str | None] = mapped_column(sa.Text, default=None)
    commit_sha: Mapped[str] = mapped_column(sa.Text, default="")
    status: Mapped[str] = mapped_column(sa.Text, default=JobStatus.queued.value, index=True)
    attempt: Mapped[int] = mapped_column(sa.Integer, default=0)
    error: Mapped[str | None] = mapped_column(sa.Text, default=None)
    worker_id: Mapped[str | None] = mapped_column(sa.Text, default=None)
    enqueued_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    started_at: Mapped[datetime | None] = mapped_column(default=None)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)
    usage: Mapped[dict | None] = mapped_column(JSONVariant, default=None)


class Delivery(Base):
    """Webhook idempotency: one row per processed delivery GUID."""

    __tablename__ = "deliveries"

    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_guid: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)
    event: Mapped[str] = mapped_column(sa.Text)
    action: Mapped[str | None] = mapped_column(sa.Text, default=None)
    payload_sha256: Mapped[str] = mapped_column(sa.Text)
    received_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (
        # one review per head that is posted OR being posted (the pre-post claim,
        # alembic review_0001): a second poster fails before its GitHub call
        sa.Index(
            "ix_reviews_post_claim_unique",
            "pull_request_id",
            "commit_sha",
            unique=True,
            postgresql_where=sa.text("status IN ('posted', 'posting')"),
            sqlite_where=sa.text("status IN ('posted', 'posting')"),
        ),
        # the Trust page window scan (alembic trust_0001)
        sa.Index("ix_reviews_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    review_job_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("review_jobs.id", ondelete="CASCADE"), index=True
    )
    pull_request_id: Mapped[int] = mapped_column(
        sa.ForeignKey("pull_requests.id", ondelete="CASCADE"), index=True
    )
    commit_sha: Mapped[str] = mapped_column(sa.Text)
    summary: Mapped[str] = mapped_column(sa.Text, default="")
    models: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    comment_id: Mapped[int | None] = mapped_column(sa.BigInteger, default=None)
    status: Mapped[str] = mapped_column(sa.Text, default=ReviewStatus.draft.value)
    claimed_at: Mapped[datetime | None] = mapped_column(default=None)  # 'posting' since
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())


class Finding(Base):
    __tablename__ = "findings"

    id: Mapped[int] = mapped_column(primary_key=True)
    review_id: Mapped[int] = mapped_column(
        sa.ForeignKey("reviews.id", ondelete="CASCADE"), index=True
    )
    external_key: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)
    category: Mapped[str] = mapped_column(sa.Text)
    severity: Mapped[str] = mapped_column(sa.Text)
    file_path: Mapped[str] = mapped_column(sa.Text)
    line_start: Mapped[int] = mapped_column(sa.Integer)
    line_end: Mapped[int] = mapped_column(sa.Integer)
    anchor_sha: Mapped[str] = mapped_column(sa.Text, default="")
    hunk_header: Mapped[str] = mapped_column(sa.Text, default="")
    title: Mapped[str] = mapped_column(sa.Text)
    description: Mapped[str] = mapped_column(sa.Text, default="")
    evidence: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    suggested_fix: Mapped[str] = mapped_column(sa.Text, default="")
    confidence: Mapped[float] = mapped_column(Numeric(4, 3), default=0.0)
    gate_status: Mapped[str] = mapped_column(sa.Text, default=GateStatus.pending.value)
    gate_reason: Mapped[dict | None] = mapped_column(JSONVariant, default=None)
    comment_id: Mapped[int | None] = mapped_column(sa.BigInteger, default=None)
    # the GitHub id of this finding's own inline comment, read right after the
    # review posted it (migration proof_0003); the proof job edits by this id
    inline_comment_id: Mapped[int | None] = mapped_column(sa.BigInteger, default=None)
    # proof-carrying findings (ido.proof): None = no proof attempted;
    # proven | not_proven | error | skipped. `proof` holds the test code, the
    # reproduce command and the sandbox runner's output (migration proof_0001).
    proof_status: Mapped[str | None] = mapped_column(sa.Text, default=None, index=True)
    proof: Mapped[dict | None] = mapped_column(JSONVariant, default=None)
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())


class GateCheck(Base):
    """The gate's own audit trail: every G0 check result, pass or fail."""

    __tablename__ = "gate_checks"

    id: Mapped[int] = mapped_column(primary_key=True)
    finding_id: Mapped[int] = mapped_column(
        sa.ForeignKey("findings.id", ondelete="CASCADE"), index=True
    )
    check_name: Mapped[str] = mapped_column(sa.Text)
    result: Mapped[str] = mapped_column(sa.Text)
    detail: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())


class AuditEvent(Base):
    """Append-only. No updates, no deletes — enforced by usage, not just intent."""

    __tablename__ = "audit_events"
    # spec index "audit_events.pull_request_id + timestamp": the PR is keyed
    # through (entity_type, entity_id) here (migration human_0001)
    __table_args__ = (
        sa.Index("ix_audit_events_entity_time", "entity_type", "entity_id", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    actor: Mapped[str] = mapped_column(sa.Text)  # ido-worker | api | user:<login>
    action: Mapped[str] = mapped_column(sa.Text, index=True)
    entity_type: Mapped[str] = mapped_column(sa.Text)
    entity_id: Mapped[str] = mapped_column(sa.Text)
    job_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, default=None, index=True)
    payload: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class EvalRun(Base):
    """One harness execution: aggregate metrics + full config attribution."""

    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    harness_version: Mapped[str] = mapped_column(sa.Text)
    dataset_name: Mapped[str] = mapped_column(sa.Text)
    config_hash: Mapped[str] = mapped_column(sa.Text)
    model: Mapped[str] = mapped_column(sa.Text, default="")
    simulated: Mapped[bool] = mapped_column(default=False)
    runs_per_case: Mapped[int] = mapped_column(sa.Integer, default=1)
    started_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    finished_at: Mapped[datetime | None] = mapped_column(default=None)
    aggregate: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class EvalCaseResult(Base):
    """One case's metrics + the exact findings snapshot that produced them."""

    __tablename__ = "eval_case_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    eval_run_id: Mapped[int] = mapped_column(
        sa.ForeignKey("eval_runs.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str] = mapped_column(sa.Text, index=True)
    metrics: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    findings_snapshot: Mapped[list] = mapped_column(JSONVariant, default=list)
    expected_snapshot: Mapped[list] = mapped_column(JSONVariant, default=list)


class FixStatus(enum.StrEnum):
    preview_pending = "preview_pending"
    preview_ready = "preview_ready"
    awaiting_approval = "awaiting_approval"
    approved = "approved"
    rejected = "rejected"
    applied = "applied"
    failed = "failed"
    expired = "expired"


class FixRequest(Base):
    """One-click fix state machine (plan Section 12).

    Ido never pushes to the PR branch — the only mutation is a new
    `ido/fix/*` branch created AFTER explicit human approval, from the
    exact validated patch bytes (never regenerated).
    """

    __tablename__ = "fix_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    external_key: Mapped[str] = mapped_column(sa.Text, unique=True, index=True)  # FX-XXXXX
    finding_id: Mapped[int] = mapped_column(
        sa.ForeignKey("findings.id", ondelete="CASCADE"), index=True
    )
    requested_by_login: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[str] = mapped_column(
        sa.Text, default=FixStatus.preview_pending.value, index=True
    )
    preview_diff: Mapped[str] = mapped_column(sa.Text, default="")
    validation: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    base_sha: Mapped[str] = mapped_column(sa.Text, default="")
    branch: Mapped[str] = mapped_column(sa.Text, default="")
    fix_pr_number: Mapped[int | None] = mapped_column(sa.Integer, default=None)
    comment_id: Mapped[int | None] = mapped_column(sa.BigInteger, default=None)
    error: Mapped[str | None] = mapped_column(sa.Text, default=None)
    expires_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=sa.func.now(), onupdate=utcnow)


class Learning(Base):
    """Learnings v0: a verifier-rejected finding, remembered per repo.

    Soft rule (plan Phase 6): a near-identical repeat candidate is
    suppressed before it can be posted — with its own gate check row, so
    suppression is visible and auditable, never silent.
    """

    __tablename__ = "learnings"
    __table_args__ = (
        sa.Index("ix_learnings_repo_file_fp", "repository_id", "file_path", "fingerprint"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    repository_id: Mapped[int] = mapped_column(
        sa.ForeignKey("repositories.id", ondelete="CASCADE"), index=True
    )
    file_path: Mapped[str] = mapped_column(sa.Text)
    line_bucket: Mapped[int] = mapped_column(sa.Integer)  # line // 10
    fingerprint: Mapped[str] = mapped_column(sa.Text)  # normalized title words
    source: Mapped[str] = mapped_column(sa.Text, default="verifier")  # verifier|judge
    source_ref: Mapped[str] = mapped_column(sa.Text, default="")  # finding external_key
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())


def utcnow_naive() -> datetime:
    """UTC wall clock without tzinfo: compares cleanly on sqlite and Postgres."""
    return datetime.now(UTC).replace(tzinfo=None)


class LlmSpend(Base):
    """One row per LLM call (BR-009 cost constraint, TRD "AI cost per review").

    Written by ido.llm.budget as each call returns, so the day/month caps see
    spend from every worker, and per-review cost is a plain SUM by job.
    Cache hits are recorded with cost 0 so the call count stays honest.
    """

    __tablename__ = "llm_spend"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime, default=utcnow_naive, index=True)
    review_job_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("review_jobs.id", ondelete="SET NULL"), default=None, index=True
    )
    fix_request_id: Mapped[str | None] = mapped_column(sa.Text, default=None)
    installation_id: Mapped[int | None] = mapped_column(sa.Integer, default=None, index=True)
    role: Mapped[str] = mapped_column(sa.Text)  # triage|security|logic|quality|verifier|...
    model: Mapped[str] = mapped_column(sa.Text)
    prompt_tokens: Mapped[int] = mapped_column(sa.Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(sa.Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(sa.Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(sa.Float, default=0.0)
    cached: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    degraded: Mapped[bool] = mapped_column(sa.Boolean, default=False)


class StaticFindingRecord(Base):
    """Raw static-tool output per review run (spec TRD table `static_findings`).

    Every placed Semgrep/CodeQL result for a touched file is kept here, also
    the ones not posted (outside the change). `finding_key` links a row to the
    posted/stored `findings` row it produced (after static+LLM fusion).
    """

    __tablename__ = "static_findings"

    id: Mapped[int] = mapped_column(primary_key=True)
    pull_request_id: Mapped[int] = mapped_column(
        sa.ForeignKey("pull_requests.id", ondelete="CASCADE"), index=True
    )
    review_job_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("review_jobs.id", ondelete="CASCADE"), default=None, index=True
    )
    review_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("reviews.id", ondelete="CASCADE"), default=None
    )
    commit_sha: Mapped[str] = mapped_column(sa.Text, default="")
    tool: Mapped[str] = mapped_column(sa.Text)  # semgrep | codeql
    tool_version: Mapped[str] = mapped_column(sa.Text, default="")
    rule_id: Mapped[str] = mapped_column(sa.Text)
    cwe: Mapped[list] = mapped_column(JSONVariant, default=list)
    severity: Mapped[str] = mapped_column(sa.Text)
    category: Mapped[str] = mapped_column(sa.Text)
    file_path: Mapped[str] = mapped_column(sa.Text)
    line_start: Mapped[int] = mapped_column(sa.Integer)
    line_end: Mapped[int] = mapped_column(sa.Integer)
    title: Mapped[str] = mapped_column(sa.Text, default="")
    message: Mapped[str] = mapped_column(sa.Text, default="")
    evidence: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    in_diff: Mapped[bool] = mapped_column(sa.Boolean, default=False)  # reportable inline
    finding_key: Mapped[str | None] = mapped_column(sa.Text, default=None)
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())


# Human-resolution + API access tables live in their own module; importing it
# here registers them on Base for every `import ido.db.models`.
# Self-serve teams, plans and billing (docs/billing.md).
from ido.db.models_billing import (  # noqa: E402,F401
    BillingEvent,
    Plan,
    PlanUsage,
    RefundOwed,
    Subscription,
    Tenant,
    TenantInvite,
    TenantMember,
)
from ido.db.models_human import (  # noqa: E402,F401
    ApiKey,
    FindingState,
    Resolution,
    User,
)

# Acceptance tracking (what happened to each posted finding).
from ido.db.models_outcomes import FindingOutcome  # noqa: E402,F401

# Production error -> fix PR -> guarded auto-merge (src/ido/prodfix).
from ido.db.models_prodfix import (  # noqa: E402,F401
    ProdfixKillSwitch,
    ProdfixWebhookKey,
    ProductionIncident,
)
