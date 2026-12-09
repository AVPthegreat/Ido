// Wire types for Ido's /api/v1 (camelCase, as served by the backend schemas).

export interface Pagination {
  page: number;
  perPage: number;
  total: number;
  totalPages: number;
}

export interface Paged<T> {
  data: T[];
  pagination: Pagination;
}

export interface AuthMethods {
  apiKey: boolean;
  github: boolean;
  githubStartUrl: string | null;
}

export interface GitHubSession {
  token: string;
  expiresAt: string;
  login: string;
  role: Me["role"];
}

export interface Me {
  login: string;
  role: "REPO_ADMIN" | "REVIEWER" | "VIEWER";
  scopes: string[];
  allowedRepositories: string[] | null;
  keyPrefix: string;
}

export interface Installation {
  id: number;
  githubInstallationId: number;
  account: string;
  accountType: string;
  status: string;
  lastEventAt: string | null;
  lastEvent: string | null;
  webhookActive: boolean;
}

/** How a review actually ran. "ai": the AI agents ran. The static_only_* modes ran only the free
 * static tools (Semgrep/CodeQL): the daily cost cap was reached, the diff was too large for the AI,
 * the deployment is in static-only mode, or the AI model was unavailable. "skipped": nothing new to
 * review on this push (incremental re-review). Older API versions do not send these fields. */
export type ReviewMode =
  | "ai"
  | "static_only_budget"
  | "static_only_oversized"
  | "static_only_config"
  | "static_only_llm_error"
  | "static_only"
  | "skipped";

export interface Repository {
  id: number;
  githubRepoId: number;
  fullName: string;
  defaultBranch: string;
  active: boolean;
  demo: boolean;
  installation: Installation;
  pullRequestCount: number;
  openFindingCount: number;
  lastActivityAt: string | null;
  // added for the dashboard rework (optional: older API versions omit them)
  reviewCount?: number;
  findingCount?: number;
  lastReviewAt?: string | null;
  /** Open findings in the latest review of each PR, per severity. */
  openBySeverity?: Record<string, number>;
}

export interface Job {
  id: string;
  pullRequestId: number;
  status: "queued" | "running" | "succeeded" | "failed" | "dead" | string;
  trigger: string;
  attempt: number;
  commitSha: string;
  error: string | null;
  enqueuedAt: string | null;
  startedAt: string | null;
  finishedAt: string | null;
  durationSeconds: number | null;
}

export interface FindingCounts {
  total: number;
  open: number;
  resolved: number;
  dismissed: number;
  falsePositive: number;
  bySeverity: Record<string, number>;
  byCategory: Record<string, number>;
  bySource: Record<string, number>;
}

export type ReviewState =
  | "PR_OPENED"
  | "QUEUED"
  | "STATIC_ANALYSIS_RUNNING"
  | "AGENT_REVIEW_RUNNING"
  | "AGGREGATING"
  | "COMMENTS_POSTED"
  | "UNDER_HUMAN_REVIEW"
  | "RESOLVED"
  | "ANALYSIS_FAILED";

export interface PullRequest {
  id: number;
  number: number;
  title: string;
  author: string;
  state: string;
  headSha: string;
  headRef: string;
  baseRef: string;
  htmlUrl: string;
  repository: { id: number; fullName: string };
  openedAt: string | null;
  updatedAt: string | null;
  reviewState: ReviewState;
  latestJob: Job | null;
  findingCounts: FindingCounts;
  // added for the dashboard rework (optional: older API versions omit them)
  /** How many reviews Ido ran on this PR (one per push it reviewed). */
  reviewCount?: number;
  /** When Ido first saw the PR (first review job queued). Stable: used for "newest first". */
  firstSeenAt?: string | null;
  lastReviewAt?: string | null;
  latestReviewMode?: ReviewMode | null;
}

export interface Review {
  id: number;
  commitSha: string;
  status: string;
  pipeline: string;
  summary: string;
  commentId: number | null;
  createdAt: string | null;
  mode?: ReviewMode;
  /** One plain sentence on why the mode is not "ai" (e.g. "Today's cost cap ($1.00) was reached."). */
  modeReason?: string | null;
}

/** One review in a PR's history (newest first). */
export interface ReviewBrief {
  id: number;
  commitSha: string;
  status: string;
  pipeline: string;
  mode: ReviewMode;
  modeReason: string | null;
  /** Findings that passed the verification gate in this review. */
  findingCount: number;
  bySeverity: Record<string, number>;
  commentPosted: boolean;
  createdAt: string | null;
  costUsd: number | null;
}

export interface PullRequestDetail extends PullRequest {
  jobs: Job[];
  latestReview: Review | null;
  reviews?: ReviewBrief[];
}

export type FindingStatus = "OPEN" | "RESOLVED" | "DISMISSED" | "FALSE_POSITIVE";
export type ResolutionAction = "RESOLVED" | "DISMISSED" | "FALSE_POSITIVE" | "REOPENED";

export interface Resolution {
  id: number;
  findingId: number;
  resolution: ResolutionAction;
  previousStatus: FindingStatus;
  reason: string;
  resolvedBy: string;
  via: string;
  createdAt: string | null;
}

export interface Provenance {
  kind: "agent" | "tool";
  name: string;
  agentType: "security" | "logic" | "quality" | null;
  model: string | null;
  promptVersion: string | null;
  toolVersion: string | null;
  ruleId: string | null;
  pipeline: string | null;
  /** CWE ids from the static rule (static findings only). */
  cwe?: string[];
  /** Every source after static/LLM fusion, e.g. ["Semgrep (rule, CWE-89)", "Security agent"]. */
  contributors?: string[];
  /** An agent finding folded into a static finding: that finding's key. */
  mergedInto?: string | null;
}

export interface Finding {
  id: number;
  key: string;
  reviewId: number;
  pullRequestId: number;
  repository: { id: number; fullName: string };
  title: string;
  category: string;
  severity: "critical" | "high" | "medium" | "low" | string;
  confidence: number;
  filePath: string;
  lineStart: number;
  lineEnd: number;
  lineRange: number[];
  explanation: string;
  suggestedFix: string;
  evidence: {
    quotes: string[];
    hunkHeader: string;
    verifier: { verdict?: string; justification?: string } | null;
    staticSignals: unknown[];
  };
  source: Provenance;
  gateStatus: string;
  gateReason: string | null;
  gateChecks: { name: string; result: string; detail: Record<string, unknown> }[];
  commentPosted: boolean;
  status: FindingStatus;
  lastResolution: Resolution | null;
  createdAt: string | null;
}

export interface AuditContext {
  repositoryId: number;
  repositoryFullName: string;
  pullRequestId: number;
  pullRequestNumber: number;
  pullRequestTitle: string;
}

export interface AuditEvent {
  id: number;
  occurredAt: string | null;
  actor: string;
  action: string;
  entityType: string;
  entityId: string;
  jobId: string | null;
  payload: Record<string, unknown>;
  /** The repository and PR the event belongs to, when it belongs to one (newer API only). */
  context?: AuditContext | null;
}

/** GET /api/v1/audit-events/facets: what the filters can offer. */
export interface AuditFacets {
  actions: { action: string; count: number }[];
  actors: { actor: string; count: number }[];
  firstAt: string | null;
  lastAt: string | null;
}

export interface Summary {
  repositories: number;
  pullRequests: number;
  jobsByStatus: Record<string, number>;
  findings: FindingCounts;
  humanDismissalRateByCategory: {
    category: string;
    findings: number;
    dismissed: number;
    falsePositive: number;
    resolved: number;
    dismissalRate: number | null;
  }[];
  recentActivity: AuditEvent[];
}

export interface BenchmarkRun {
  id: number;
  dataset: string;
  model: string;
  simulated: boolean;
  runsPerCase: number;
  harnessVersion: string;
  configHash: string;
  startedAt: string | null;
  finishedAt: string | null;
  metrics: Record<string, unknown>;
}

export interface Benchmark extends Paged<BenchmarkRun> {
  targets: Record<string, number>;
}

/** One configuration in eval/results/bench/latest.json (GET /api/eval/bench/latest). */
export interface BenchConfig {
  provider: "none" | "real" | "fake";
  model: string | null;
  dataset: string;
  split: string;
  cases: number;
  run_at: string;
  report: string;
  overall: {
    cases: number;
    errors: number;
    bugs: number;
    posted: number;
    tp: number;
    fp: number;
    precision: number | null;
    recall: number | null;
    f1: number | null;
    fpr_clean_prs: number | null;
    line_grounding: number | null;
    latency_ms_p50: number | null;
    cost_usd_per_review: number | null;
  };
}

export interface BenchLatest {
  schema: number;
  updated_at: string;
  note: string;
  configs: Record<string, BenchConfig>;
}

/** The real-world benchmark (GET /api/eval/real/summary, trimmed from eval/results/real/summary.json). */
export interface RealRun {
  label: string;
  config: string;
  what: string;
  model: string | null;
  variant?: unknown;
  overall: Pick<
    BenchConfig["overall"],
    "cases" | "errors" | "bugs" | "posted" | "tp" | "fp" | "precision" | "recall" | "f1" | "fpr_clean_prs" | "line_grounding" | "latency_ms_p50" | "cost_usd_per_review"
  > & { clean_prs: number | null };
}

export interface RealSummary {
  dataset: string;
  runs: RealRun[];
}

/** GET /api/v1/stats/spend: LLM usage and spend. Caps, org totals and unattributed money are null
 * for a key limited to some repositories (they would reveal other tenants' usage). */
export interface SpendWindow {
  spent: number;
  cap: number | null;
  remaining: number | null;
}

export interface Spend {
  currency: string;
  scope: "all" | "repositories";
  days: number;
  windowStartUtc: string;
  generatedAtUtc: string;
  today: SpendWindow;
  month: SpendWindow;
  caps: { perReviewUsd: number; perReviewTokens: number; perInstallationDayUsd: number };
  reviews: {
    count: number;
    totalUsd: number;
    avgUsd: number | null;
    medianUsd: number | null;
    maxUsd: number | null;
    // repository context beyond the diff: extra input tokens and their estimated cost (inside totalUsd)
    repoContextReviews?: number;
    repoContextTokens?: number;
    repoContextUsd?: number;
  };
  daily: {
    date: string;
    costUsd: number;
    calls: number;
    /** Reviews with at least one model call (AI reviews) that day. */
    reviews: number;
    /** Every review that day, AI or not (newer API only). */
    allReviews?: number;
    staticOnlyReviews?: number;
  }[];
  /** Every review in the window by how it ran (newer API only). */
  reviewModes?: ReviewModeCounts;
  /** Day of the first recorded model call: spend before it was not tracked (newer API only). */
  spendTrackingSince?: string | null;
  /** Day of the first review of any kind (newer API only). */
  firstReviewAt?: string | null;
  byRepository: {
    repositoryId: number;
    fullName: string;
    reviews: number;
    fixes: number;
    calls: number;
    tokens: number;
    costUsd: number;
    avgReviewUsd: number | null;
  }[];
  byRoleModel: { role: string; model: string; calls: number; tokens: number; costUsd: number }[];
  unattributedUsd: number | null;
}

export interface ReviewModeCounts {
  total: number;
  ai: number;
  staticOnlyBudget: number;
  staticOnlyOversized: number;
  staticOnlyOther: number;
  skipped: number;
}

export type AcceptanceOutcome = "fixed" | "accepted" | "dismissed" | "rejected" | "ignored";

export interface AcceptanceCounts {
  posted: number;
  open: number;
  fixed: number;
  accepted: number;
  dismissed: number;
  rejected: number;
  ignored: number;
  decided: number;
  acceptanceRate: number | null;
  dismissalRate: number | null;
}

export interface Acceptance {
  scope: "all" | "repositories";
  days: number;
  windowStartUtc: string;
  generatedAtUtc: string;
  totals: AcceptanceCounts;
  byRepository: (AcceptanceCounts & { repositoryId: number; fullName: string })[];
  byCategory: (AcceptanceCounts & { category: string })[];
  bySeverity: (AcceptanceCounts & { severity: string })[];
  byAgent: (AcceptanceCounts & { agent: string })[];
  /** Per UTC day a finding was posted (newer API only). */
  daily?: (AcceptanceCounts & { date: string })[];
  /** The pull requests behind the numbers, most posted findings first, at most 50 (newer API only). */
  pullRequests?: (AcceptanceCounts & {
    pullRequestId: number;
    number: number;
    title: string;
    repository: string;
    lastPostedAt: string | null;
  })[];
  /** Day of the first posted finding ever (all time, newer API only). */
  firstPostedAt?: string | null;
  recent: {
    findingKey: string;
    title: string;
    category: string;
    severity: string;
    repository: string;
    pullRequestNumber: number;
    outcome: AcceptanceOutcome;
    reason: string;
    decidedBy: string;
    atUtc: string;
  }[];
}

// --- self-serve teams, plans and billing (/api/v1/teams, /api/v1/billing) ---------------

export interface PlanInfo {
  code: string;
  name: string;
  reviewsPerMonth: number;
  maxRepositories: number | null;
  perSeat: boolean;
  priceInr: number;
  priceUsd: number;
}

export type TeamRole = "admin" | "instructor" | "member" | "student";

export interface TeamSummary {
  id: number;
  name: string;
  role: TeamRole;
  status: string;
}

export interface TeamList {
  data: TeamSummary[];
  selfServe: boolean;
}

export interface TeamUsage {
  plan: PlanInfo;
  state: "free" | "active" | "grace" | "lapsed" | "ending";
  seats: number;
  reviewsUsed: number;
  reviewLimit: number;
  resetsAt: string;
  paused: boolean;
  banner: string | null;
  subscriptionStatus: string | null;
  subscriptionProvider: string | null;
  currentPeriodEnd: string | null;
  cancelAtPeriodEnd: boolean;
  duplicateSubscription: boolean;
  refundOwed: boolean;
  canResume: boolean;
}

export interface BillingProviderInfo {
  name: string;
  currency: "INR" | "USD";
  state: "ok" | "not_configured" | "refused_live" | "invalid_key";
  live: boolean;
}

export interface BillingConfig {
  configured: boolean;
  live: boolean;
  providers: BillingProviderInfo[];
  plans: PlanInfo[];
}

export interface Team {
  id: number;
  name: string;
  role: TeamRole;
  status: string;
  installationStatus: string;
  checklist: {
    appInstalled: boolean;
    repositoriesSelected: boolean;
    firstReview: boolean;
    teammatesInvited: boolean;
    done: boolean;
  };
  usage: TeamUsage;
  members: { userId: number; login: string; role: TeamRole }[];
  invites: { id: number; login: string; role: string; expiresAt: string | null; status: string }[];
  repositories: { id: number; fullName: string; isActive: boolean; covered: boolean }[];
  billing: BillingConfig;
}

// --- teaching mode (/api/v1/concepts, /api/v1/teaching/overview) -----------------

export interface Concept {
  id: string;
  title: string;
  category: string;
  summary: string;
  explanation: string;
  question: string;
  cwe: string[];
  example: { language: string; risky: string; safer: string };
}

export interface TeachingHalf {
  posted: number;
  pullRequests: number;
  findingsPerPr: number | null;
  decided: number;
  actedRate: number | null;
}

export interface StudentConcept {
  concept: string;
  title: string;
  posted: number;
  pullRequests: number;
  repeat: boolean;
  accepted: number;
  fixed: number;
  dismissed: number;
  rejected: number;
  ignored: number;
  open: number;
}

export interface TeachingStudent {
  login: string;
  repositories: string[];
  batches: string[];
  pullRequests: number;
  posted: number;
  accepted: number;
  fixed: number;
  dismissed: number;
  rejected: number;
  ignored: number;
  open: number;
  decided: number;
  actedRate: number | null;
  concepts: StudentConcept[];
  repeatConcepts: string[];
  firstHalf: TeachingHalf;
  secondHalf: TeachingHalf;
  trend: "improving" | "steady" | "slipping" | null;
}

export interface TeachingOverview {
  scope: "all" | "repositories" | "self";
  days: number;
  windowStartUtc: string;
  midpointUtc: string;
  generatedAtUtc: string;
  repositories: { id: number; fullName: string; installationId: number; level: string; batch: string | null }[];
  options: { installations: { id: number; account: string }[]; repositories: string[]; batches: string[] };
  students: TeachingStudent[];
  concepts: {
    concept: string;
    title: string;
    posted: number;
    students: number;
    repeatStudents: number;
    /** students flagged for this concept in two or more pull requests (at most 50) */
    repeatLogins: string[];
    /** repeating students not listed in repeatLogins */
    repeatLoginsMore?: number;
  }[];
  /** concepts ranked by how many students repeat them (at most 10) */
  topRepeats: TeachingTopRepeat[];
  /** one entry per UTC week (Monday start) of the window, oldest first, empty weeks included */
  timeline: TeachingWeek[];
}

export interface TeachingTopRepeat {
  concept: string;
  title: string;
  repeatStudents: number;
  students: number;
  posted: number;
  /** at most 50 logins; the rest are counted in moreLogins */
  logins: string[];
  moreLogins?: number;
}

export interface TeachingWeek {
  weekStartUtc: string;
  posted: number;
  /** findings on a concept the same student was already flagged for in an earlier pull request */
  repeats: number;
  pullRequests: number;
  students: number;
  topConcepts: { concept: string; title: string; posted: number }[];
}

// --- overview (GET /api/v1/stats/overview) -------------------------------------------

export interface OverviewDay {
  date: string;
  reviews: number;
  aiReviews: number;
  staticOnlyReviews: number;
  skippedReviews: number;
  /** New findings first seen that day (deduplicated per PR across re-reviews). */
  findings: number;
  critical: number;
  high: number;
  medium: number;
  low: number;
  costUsd: number;
  /** Median minutes from the review being queued to it finishing, null when none finished. */
  medianMinutesToReview: number | null;
}

export interface Overview {
  scope: "all" | "repositories";
  days: number;
  windowStartUtc: string;
  generatedAtUtc: string;
  totals: {
    repositories: number;
    /** Repositories with at least one reviewed PR. */
    activeRepositories: number;
    pullRequests: number;
    /** PRs with a review in the window. */
    pullRequestsReviewed: number;
    reviews: number;
    findings: number;
    openFindings: number;
    costUsd: number;
    cleanPullRequests: number;
  };
  reviewModes: ReviewModeCounts;
  daily: OverviewDay[];
  findingsBySeverity: Record<string, number>;
  findingsByCategory: { category: string; count: number }[];
  topRepositories: {
    repositoryId: number;
    fullName: string;
    pullRequests: number;
    reviews: number;
    findings: number;
    critical: number;
    high: number;
    openFindings: number;
    costUsd: number;
  }[];
  notableFindings: {
    findingId: number;
    key: string;
    title: string;
    severity: string;
    category: string;
    repositoryId: number;
    repository: string;
    pullRequestId: number;
    pullRequestNumber: number;
    pullRequestTitle: string;
    filePath: string;
    lineStart: number;
    createdAt: string | null;
  }[];
  timeToReview: { count: number; p50Minutes: number | null; p90Minutes: number | null };
  spendTrackingSince: string | null;
  firstReviewAt: string | null;
}

/** GET /api/v1/stats/trust (docs/trust.md). */
export interface Trust {
  scope: "all" | "repositories";
  days: number;
  windowStartUtc: string;
  generatedAtUtc: string;
  findings: {
    posted: number;
    bySeverity: Record<string, number>;
    proof: {
      serious: number;
      proven: number;
      notProven: number;
      error: number;
      skipped: number;
      timeBudgetStopped: number;
      notAttempted: number;
      skippedByReason: { sandboxUnavailable: number; budget: number; noRunner: number; other: number };
      humanVerdicts: { accepted: number; dismissed: number; rejected: number; decided: number };
      precision: number | null;
    };
  };
  silence: {
    reviewedPullRequests: number;
    silentPullRequests: number;
    silentShare: number | null;
    postedReviews: number;
    nothingFoundReviews: number;
    incompleteReviews: number;
  };
  cost: {
    aiReviews: number;
    totalUsd: number;
    medianUsd: number | null;
    timeToFirstComment: { count: number; p50Minutes: number | null; p90Minutes: number | null };
  };
  moneyGuard: {
    reviewedPullRequests: number;
    checkedPullRequests: number;
    byLevel: { high: number; incomplete: number; low: number; none: number; other: number };
  };
}
