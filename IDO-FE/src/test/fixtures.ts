// Shapes copied from real /api/v1 responses on the seeded demo dataset.
import type { Finding, Me, PullRequestDetail, Repository, Summary } from "../types";

export const ME: Me = {
  login: "meera",
  role: "REVIEWER",
  scopes: ["read", "resolve"],
  allowedRepositories: null,
  keyPrefix: "abcdefghij",
};

export const REPO: Repository = {
  id: 1,
  githubRepoId: 990000001,
  fullName: "ido-demo/payments-api",
  defaultBranch: "main",
  active: true,
  demo: true,
  installation: {
    id: 1,
    githubInstallationId: 990001,
    account: "ido-demo",
    accountType: "Organization",
    status: "active",
    lastEventAt: new Date(Date.now() - 3 * 60_000).toISOString(),
    lastEvent: "pull_request.synchronize",
    webhookActive: true,
  },
  pullRequestCount: 2,
  openFindingCount: 2,
  lastActivityAt: new Date().toISOString(),
};

export const SUMMARY: Summary = {
  repositories: 1,
  pullRequests: 2,
  jobsByStatus: { succeeded: 1 },
  findings: {
    total: 4,
    open: 2,
    resolved: 1,
    dismissed: 1,
    falsePositive: 0,
    bySeverity: {},
    byCategory: {},
    bySource: {},
  },
  humanDismissalRateByCategory: [],
  recentActivity: [],
};

const baseFinding: Finding = {
  id: 1,
  key: "F-DEMQ1",
  reviewId: 1,
  pullRequestId: 1,
  repository: { id: 1, fullName: "ido-demo/payments-api" },
  title: "SQL query built by string concatenation (SQL injection)",
  category: "security",
  severity: "critical",
  confidence: 0.94,
  filePath: "app/payments/refunds.py",
  lineStart: 42,
  lineEnd: 43,
  lineRange: [42, 43],
  explanation: "The refund lookup builds SQL by concatenating order_id.",
  suggestedFix: 'cursor.execute("... %s", (order_id,))',
  evidence: {
    quotes: ['cursor.execute("SELECT * FROM refunds WHERE order_id = " + order_id)'],
    hunkHeader: "@@ -39,6 +39,8 @@",
    verifier: { verdict: "CONFIRMED", justification: "flows from request.json" },
    staticSignals: ["sql_string_concat"],
  },
  source: {
    kind: "agent",
    name: "security-specialist",
    agentType: "security",
    model: "demo-model",
    promptVersion: "specialist-v1",
    toolVersion: null,
    ruleId: null,
    pipeline: "multi",
  },
  gateStatus: "passed",
  gateReason: null,
  gateChecks: [
    { name: "file_in_diff", result: "pass", detail: {} },
    { name: "anchor_in_hunk", result: "pass", detail: {} },
  ],
  commentPosted: true,
  status: "OPEN",
  lastResolution: null,
  createdAt: null,
};

export const FINDINGS: Finding[] = [
  baseFinding,
  {
    ...baseFinding,
    id: 2,
    key: "F-DEMT1",
    title: "Hardcoded key found by Semgrep",
    severity: "high",
    source: {
      kind: "tool",
      name: "semgrep",
      agentType: null,
      model: null,
      promptVersion: null,
      toolVersion: "1.180.0",
      ruleId: "python.secrets",
      pipeline: "multi",
      cwe: ["CWE-798"],
      contributors: ["Semgrep (python.secrets, CWE-798)", "Security agent"],
      mergedInto: null,
    },
  },
];

export const PR: PullRequestDetail = {
  id: 1,
  number: 42,
  title: "Add partial refunds endpoint",
  author: "demo-dev-asha",
  state: "open",
  headSha: "abc1234def",
  headRef: "feature/demo-42",
  baseRef: "main",
  htmlUrl: "https://github.com/ido-demo/payments-api/pull/42",
  repository: { id: 1, fullName: "ido-demo/payments-api" },
  openedAt: null,
  updatedAt: new Date().toISOString(),
  reviewState: "COMMENTS_POSTED",
  latestJob: null,
  findingCounts: {
    total: 2,
    open: 2,
    resolved: 0,
    dismissed: 0,
    falsePositive: 0,
    bySeverity: { critical: 1, high: 1 },
    byCategory: { security: 2 },
    bySource: { agent: 1, tool: 1 },
  },
  jobs: [],
  latestReview: null,
};

type Handler = (url: URL, init: RequestInit) => { status?: number; body: unknown } | undefined;

export function mockFetch(handler: Handler) {
  const calls: { url: URL; init: RequestInit }[] = [];
  const fn = async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://localhost");
    calls.push({ url, init });
    const res = handler(url, init) ?? {
      status: 404,
      body: { error: { code: "NOT_FOUND", message: "nope", requestId: "req_x" } },
    };
    return new Response(JSON.stringify(res.body), {
      status: res.status ?? 200,
      headers: { "Content-Type": "application/json", "x-request-id": "req_hdr" },
    });
  };
  return { fn, calls };
}
