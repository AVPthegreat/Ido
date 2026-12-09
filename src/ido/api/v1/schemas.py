"""Wire models for /api/v1. camelCase on the wire (as in the spec's examples:
`requestId`, `filePath`, `lineRange`, `suggestedFix`), snake_case in Python.

These models are also the OpenAPI contract served at /docs and /openapi.json.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class Pagination(ApiModel):
    page: int
    per_page: int
    total: int
    total_pages: int


class InstallationOut(ApiModel):
    id: int
    github_installation_id: int
    account: str
    account_type: str
    status: Literal["active", "suspended", "removed"] | str
    last_event_at: str | None
    last_event: str | None
    webhook_active: bool = Field(
        description="True once a verified webhook from this installation has been received "
        "and the installation is active (US-001 'webhook is confirmed active')."
    )


class RepositoryOut(ApiModel):
    id: int
    github_repo_id: int
    full_name: str
    default_branch: str
    active: bool
    demo: bool = Field(description="Seeded demo data, not a real GitHub repository.")
    installation: InstallationOut
    pull_request_count: int
    open_finding_count: int
    last_activity_at: str | None
    review_count: int = 0
    finding_count: int = Field(default=0, description="Gate-passed findings, all reviews")
    last_review_at: str | None = None
    open_by_severity: dict[str, int] = Field(
        default_factory=dict, description="Open findings in each PR's latest review, by severity"
    )


class RepositoryList(ApiModel):
    data: list[RepositoryOut]
    pagination: Pagination


class RepoRef(ApiModel):
    id: int
    full_name: str


class JobOut(ApiModel):
    id: str
    pull_request_id: int
    status: str = Field(description="queued | running | succeeded | failed | dead")
    trigger: str
    attempt: int
    commit_sha: str
    error: str | None = Field(description="First line of the failure, if any (no stack traces).")
    enqueued_at: str | None
    started_at: str | None
    finished_at: str | None
    duration_seconds: float | None


class FindingCounts(ApiModel):
    total: int = 0
    open: int = 0
    resolved: int = 0
    dismissed: int = 0
    false_positive: int = 0
    by_severity: dict[str, int] = Field(default_factory=dict)
    by_category: dict[str, int] = Field(default_factory=dict)
    by_source: dict[str, int] = Field(default_factory=dict)


ReviewMode = Literal[
    "ai",
    "static_only_budget",
    "static_only_oversized",
    "static_only_config",
    "static_only_llm_error",
    "static_only",
    "skipped",
]

ReviewState = Literal[
    "PR_OPENED",
    "QUEUED",
    "STATIC_ANALYSIS_RUNNING",
    "AGENT_REVIEW_RUNNING",
    "AGGREGATING",
    "COMMENTS_POSTED",
    "UNDER_HUMAN_REVIEW",
    "RESOLVED",
    "ANALYSIS_FAILED",
]


class PullRequestOut(ApiModel):
    id: int
    number: int
    title: str
    author: str
    state: str
    head_sha: str
    head_ref: str
    base_ref: str
    html_url: str
    repository: RepoRef
    opened_at: str | None
    updated_at: str | None
    review_state: ReviewState = Field(description="The spec's Product States for this PR.")
    latest_job: JobOut | None
    finding_counts: FindingCounts
    review_count: int = Field(default=0, description="Reviews Ido ran on this PR")
    first_seen_at: str | None = Field(
        default=None,
        description="When Ido first saw the PR (first job queued, else opened, else first review)",
    )
    last_review_at: str | None = None
    latest_review_mode: ReviewMode | None = None


class PullRequestList(ApiModel):
    data: list[PullRequestOut]
    pagination: Pagination


class ReviewOut(ApiModel):
    id: int
    commit_sha: str
    status: str
    pipeline: str
    summary: str
    comment_id: int | None
    created_at: str | None
    mode: ReviewMode | None = None
    mode_reason: str | None = None


class ReviewBrief(ApiModel):
    id: int
    commit_sha: str
    status: str
    pipeline: str
    mode: ReviewMode
    mode_reason: str | None
    finding_count: int = Field(description="Findings that passed the verification gate")
    by_severity: dict[str, int]
    comment_posted: bool
    created_at: str | None
    cost_usd: float | None


class PullRequestDetail(PullRequestOut):
    jobs: list[JobOut]
    latest_review: ReviewOut | None
    reviews: list[ReviewBrief] = Field(default_factory=list)


class Provenance(ApiModel):
    kind: Literal["agent", "tool"]
    name: str = Field(description="e.g. security-specialist, reviewer, semgrep, codeql")
    agent_type: Literal["security", "logic", "quality"] | None = Field(
        description="The spec's agent_type (security/logic/quality); null for static tools."
    )
    model: str | None
    prompt_version: str | None
    tool_version: str | None
    rule_id: str | None
    pipeline: str | None
    cwe: list[str] = Field(
        default_factory=list, description="CWE ids from the static rule (static findings)."
    )
    contributors: list[str] = Field(
        default_factory=list,
        description=(
            "Every source behind this finding after static/LLM fusion, e.g. "
            "['Semgrep (ido.python.sql-injection.string-built-query, CWE-89)', "
            "'Security agent']. Empty for a plain agent finding."
        ),
    )
    merged_into: str | None = Field(
        default=None,
        description="For an agent finding folded into a static finding: that finding's key.",
    )


class GateCheckOut(ApiModel):
    name: str
    result: str
    detail: dict[str, Any]


class Evidence(ApiModel):
    quotes: list[str]
    hunk_header: str
    verifier: dict[str, Any] | None
    static_signals: list[Any]


class ResolutionOut(ApiModel):
    id: int
    finding_id: int
    resolution: str
    previous_status: str
    reason: str
    resolved_by: str
    via: str
    created_at: str | None


class ProofRunnerOut(ApiModel):
    backend: str | None = Field(default=None, description="jail | docker")
    isolation: list[str] = Field(default_factory=list, description="Sandbox layers applied")
    returncode: int | None = None
    timed_out: bool = False
    duration_s: float | None = None
    output: str = Field(default="", description="Test runner output (capped)")


class ProofOut(ApiModel):
    """Proof-carrying finding: a model-written test run in a sandbox on the PR head."""

    status: Literal["proven", "not_proven", "error", "skipped"]
    reason: str = ""
    language: str | None = None
    test_file: str | None = None
    test_code: str | None = None
    shareable: bool | None = Field(
        default=None,
        description="The test passed the allowlist for posted tests (shown in the PR comment)",
    )
    vet_reason: str | None = Field(
        default=None, description="Why the test is not shown in the PR comment"
    )
    grammar_ok: bool | None = Field(
        default=None,
        description="The test fits Ido's small test grammar (an extra check for this view; "
        "JS / TS tests are never posted either way)",
    )
    grammar_reason: str | None = Field(default=None, description="Why the grammar refused it")
    command_withheld: str | None = Field(default=None, description="Why no run command was posted")
    command: str | None = Field(
        default=None, description="One-line command that reproduces the bug (repo root)"
    )
    expected_exception: str | None = None
    head_sha: str | None = None
    runner: ProofRunnerOut | None = None


class FindingOut(ApiModel):
    id: int
    key: str = Field(description="Human key used in PR comments, e.g. F-3K7QD")
    review_id: int
    pull_request_id: int
    repository: RepoRef
    title: str
    category: str
    severity: str
    confidence: float
    file_path: str
    line_start: int
    line_end: int
    line_range: list[int]
    explanation: str
    suggested_fix: str
    evidence: Evidence
    source: Provenance
    gate_status: str
    gate_reason: str | None
    gate_checks: list[GateCheckOut]
    proof: ProofOut | None = Field(
        default=None, description="Proof-carrying finding result; null when not attempted"
    )
    comment_posted: bool
    status: Literal["OPEN", "RESOLVED", "DISMISSED", "FALSE_POSITIVE"]
    last_resolution: ResolutionOut | None
    created_at: str | None


class FindingList(ApiModel):
    data: list[FindingOut]
    pagination: Pagination


class AgentGroup(ApiModel):
    agent: str
    kind: str
    agent_type: str | None
    model: str | None
    prompt_version: str | None
    findings: list[FindingOut]


class AgentFindingsOut(ApiModel):
    pull_request_id: int
    review_id: int | None
    groups: list[AgentGroup]


class ResolveRequest(ApiModel):
    resolution: Literal["RESOLVED", "DISMISSED", "FALSE_POSITIVE", "REOPENED"]
    reason: str = Field(max_length=2000, description="Mandatory; 3 to 1000 characters.")

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        json_schema_extra={
            "example": {
                "resolution": "DISMISSED",
                "reason": "False positive — value is validated upstream.",
            }
        },
    )


class ResolveResponse(ApiModel):
    finding: FindingOut
    resolution: ResolutionOut


class ResolutionList(ApiModel):
    data: list[ResolutionOut]


class AuditContext(ApiModel):
    repository_id: int
    repository_full_name: str
    pull_request_id: int
    pull_request_number: int
    pull_request_title: str


class AuditEventOut(ApiModel):
    id: int
    occurred_at: str | None
    actor: str
    action: str
    entity_type: str
    entity_id: str
    job_id: str | None
    payload: dict[str, Any]
    context: AuditContext | None = Field(
        default=None, description="The repository and PR the event belongs to, if any"
    )


class ActionCount(ApiModel):
    action: str
    count: int


class ActorCount(ApiModel):
    actor: str
    count: int


class AuditFacetsOut(ApiModel):
    actions: list[ActionCount]
    actors: list[ActorCount]
    first_at: str | None
    last_at: str | None


class AuditList(ApiModel):
    data: list[AuditEventOut]
    pagination: Pagination


class MeOut(ApiModel):
    login: str
    role: str
    scopes: list[str]
    allowed_repositories: list[str] | None
    key_prefix: str


class BenchmarkRunOut(ApiModel):
    id: int
    dataset: str
    model: str
    simulated: bool
    runs_per_case: int
    harness_version: str
    config_hash: str
    started_at: str | None
    finished_at: str | None
    metrics: dict[str, Any]


class BenchmarkOut(ApiModel):
    targets: dict[str, float]
    data: list[BenchmarkRunOut]
    pagination: Pagination


class CategoryRate(ApiModel):
    category: str
    findings: int
    dismissed: int
    false_positive: int
    resolved: int
    dismissal_rate: float | None


class SummaryOut(ApiModel):
    repositories: int
    pull_requests: int
    jobs_by_status: dict[str, int]
    findings: FindingCounts
    human_dismissal_rate_by_category: list[CategoryRate]
    recent_activity: list[AuditEventOut]


class ReviewModeCounts(ApiModel):
    total: int = 0
    ai: int = 0
    static_only_budget: int = 0
    static_only_oversized: int = 0
    static_only_other: int = Field(
        default=0, description="Static-only: static-only mode, model unavailable or unknown"
    )
    skipped: int = 0


class SpendWindow(ApiModel):
    spent: float
    cap: float | None = Field(description="Shared cap; null for a key limited to some repositories")
    remaining: float | None


class SpendCaps(ApiModel):
    per_review_usd: float
    per_review_tokens: int
    per_installation_day_usd: float


class SpendReviews(ApiModel):
    count: int
    total_usd: float
    avg_usd: float | None
    median_usd: float | None
    max_usd: float | None
    saved_usd: float = Field(
        default=0.0,
        description="Estimated AI cost saved by incremental re-review and skipped pushes",
    )
    incremental: int = Field(default=0, description="Reviews that read only the pushed hunks")
    skipped_pushes: int = Field(
        default=0,
        description="Pushes not AI-reviewed (already reviewed, nothing new, or paused by a limit)",
    )
    repo_context_reviews: int = Field(
        default=0, description="Reviews that received repository context beyond the diff"
    )
    repo_context_tokens: int = Field(
        default=0,
        description="Extra input tokens sent as repository context (summed over agent calls)",
    )
    repo_context_usd: float = Field(
        default=0.0,
        description="Estimated AI cost of those extra input tokens, already inside total_usd",
    )


class SpendDay(ApiModel):
    date: str
    cost_usd: float
    calls: int
    reviews: int = Field(description="Reviews with at least one model call that day")
    all_reviews: int = Field(default=0, description="Every review that day, AI or not")
    static_only_reviews: int = 0


class SpendRepository(ApiModel):
    repository_id: int
    full_name: str
    reviews: int
    fixes: int
    calls: int
    tokens: int
    cost_usd: float
    avg_review_usd: float | None


class SpendRoleModel(ApiModel):
    role: str
    model: str
    calls: int
    tokens: int
    cost_usd: float


class SpendOut(ApiModel):
    currency: str
    scope: Literal["all", "repositories"]
    days: int
    window_start_utc: str
    generated_at_utc: str
    today: SpendWindow
    month: SpendWindow
    caps: SpendCaps
    reviews: SpendReviews
    daily: list[SpendDay]
    review_modes: ReviewModeCounts | None = None
    spend_tracking_since: str | None = Field(
        default=None, description="Day of the first recorded model call"
    )
    first_review_at: str | None = Field(default=None, description="Day of the first review")
    by_repository: list[SpendRepository]
    by_role_model: list[SpendRoleModel]
    unattributed_usd: float | None


class AcceptanceCounts(ApiModel):
    posted: int = Field(description="Findings posted inline in the window")
    open: int
    fixed: int = Field(description="A later push changed the flagged lines (not reported again)")
    accepted: int = Field(description="Marked RESOLVED by a human")
    dismissed: int
    rejected: int = Field(description="Marked FALSE_POSITIVE by a human")
    ignored: int = Field(description="PR merged or closed with the finding open, no decision")
    decided: int = Field(description="Everything except open")
    acceptance_rate: float | None = Field(description="(accepted + fixed) / decided")
    dismissal_rate: float | None = Field(description="(dismissed + rejected) / decided")


class AcceptanceRepository(AcceptanceCounts):
    repository_id: int
    full_name: str


class AcceptanceCategory(AcceptanceCounts):
    category: str


class AcceptanceSeverity(AcceptanceCounts):
    severity: str


class AcceptanceAgent(AcceptanceCounts):
    agent: str


class AcceptanceDay(AcceptanceCounts):
    date: str


class AcceptancePullRequest(AcceptanceCounts):
    pull_request_id: int
    number: int
    title: str
    repository: str
    last_posted_at: str | None


class AcceptanceDecision(ApiModel):
    finding_key: str
    title: str
    category: str
    severity: str
    repository: str
    pull_request_number: int
    outcome: Literal["fixed", "accepted", "dismissed", "rejected", "ignored"]
    reason: str
    decided_by: str = Field(description='"user:<login>" for a human decision, "ido" otherwise')
    at_utc: str


class AcceptanceOut(ApiModel):
    scope: Literal["all", "repositories"]
    days: int
    window_start_utc: str
    generated_at_utc: str
    totals: AcceptanceCounts
    by_repository: list[AcceptanceRepository]
    by_category: list[AcceptanceCategory]
    by_severity: list[AcceptanceSeverity]
    by_agent: list[AcceptanceAgent]
    recent: list[AcceptanceDecision]
    daily: list[AcceptanceDay] = Field(
        default_factory=list, description="Per UTC day a finding was posted (days with posts)"
    )
    pull_requests: list[AcceptancePullRequest] = Field(
        default_factory=list, description="Most posted findings first, at most 50"
    )
    first_posted_at: str | None = Field(
        default=None, description="Day of the first posted finding ever"
    )


class InstallCallbackRequest(ApiModel):
    installation_id: int = Field(gt=0)
    setup_action: str = Field(default="install", max_length=40)


class InstallCallbackOut(ApiModel):
    installation: InstallationOut
    repositories: list[RepositoryOut]


class ReanalyzeOut(ApiModel):
    status: Literal["enqueued"]
    job: JobOut


class OverviewTotals(ApiModel):
    repositories: int
    active_repositories: int = Field(description="Repositories with at least one reviewed PR")
    pull_requests: int
    pull_requests_reviewed: int = Field(description="PRs with a review in the window")
    reviews: int
    findings: int
    open_findings: int
    cost_usd: float
    clean_pull_requests: int


class OverviewDay(ApiModel):
    date: str
    reviews: int
    ai_reviews: int
    static_only_reviews: int
    skipped_reviews: int
    findings: int
    critical: int
    high: int
    medium: int
    low: int
    cost_usd: float
    median_minutes_to_review: float | None


class CategoryCount(ApiModel):
    category: str
    count: int


class OverviewRepository(ApiModel):
    repository_id: int
    full_name: str
    pull_requests: int
    reviews: int
    findings: int
    critical: int
    high: int
    open_findings: int
    cost_usd: float


class NotableFinding(ApiModel):
    finding_id: int
    key: str
    title: str
    severity: str
    category: str
    repository_id: int
    repository: str
    pull_request_id: int
    pull_request_number: int
    pull_request_title: str
    file_path: str
    line_start: int
    created_at: str | None


class TimeToReview(ApiModel):
    count: int
    p50_minutes: float | None
    p90_minutes: float | None


class OverviewOut(ApiModel):
    scope: Literal["all", "repositories"]
    days: int
    window_start_utc: str
    generated_at_utc: str
    totals: OverviewTotals
    review_modes: ReviewModeCounts
    daily: list[OverviewDay]
    findings_by_severity: dict[str, int]
    findings_by_category: list[CategoryCount]
    top_repositories: list[OverviewRepository]
    notable_findings: list[NotableFinding]
    time_to_review: TimeToReview
    spend_tracking_since: str | None
    first_review_at: str | None


# --- /stats/trust (docs/trust.md) -------------------------------------------------------


class TrustVerdicts(ApiModel):
    accepted: int
    dismissed: int
    rejected: int
    decided: int


class TrustSkipped(ApiModel):
    sandbox_unavailable: int
    budget: int
    no_runner: int
    other: int


class TrustProof(ApiModel):
    serious: int
    proven: int
    not_proven: int
    error: int
    skipped: int
    time_budget_stopped: int
    not_attempted: int
    skipped_by_reason: TrustSkipped
    human_verdicts: TrustVerdicts
    precision: float | None


class TrustFindings(ApiModel):
    posted: int
    by_severity: dict[str, int]
    proof: TrustProof


class TrustSilence(ApiModel):
    reviewed_pull_requests: int
    silent_pull_requests: int
    silent_share: float | None
    posted_reviews: int
    nothing_found_reviews: int
    incomplete_reviews: int


class TrustLatency(ApiModel):
    count: int
    p50_minutes: float | None
    p90_minutes: float | None


class TrustCost(ApiModel):
    ai_reviews: int
    total_usd: float
    median_usd: float | None
    time_to_first_comment: TrustLatency


class TrustMoneyLevels(ApiModel):
    high: int
    incomplete: int
    low: int
    none: int
    other: int  # a level this page does not know (a newer guard, or bad data)


class TrustMoneyGuard(ApiModel):
    reviewed_pull_requests: int
    checked_pull_requests: int
    by_level: TrustMoneyLevels


class TrustOut(ApiModel):
    scope: Literal["all", "repositories"]
    days: int
    window_start_utc: str
    generated_at_utc: str
    findings: TrustFindings
    silence: TrustSilence
    cost: TrustCost
    money_guard: TrustMoneyGuard
