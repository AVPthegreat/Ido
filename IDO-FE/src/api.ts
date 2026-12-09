// Tiny typed client for Ido's /api/v1.
//
// The API key lives in sessionStorage (cleared when the tab closes), is sent
// only as a Bearer header to the configured API origin, and is never put in
// a URL. VITE_IDO_API_BASE points the build at the API (same origin if unset).

import type {
  Acceptance,
  AuditEvent,
  AuditFacets,
  Overview,
  Concept,
  AuthMethods,
  GitHubSession,
  BenchLatest,
  Benchmark,
  Finding,
  Me,
  Paged,
  PullRequest,
  PullRequestDetail,
  RealSummary,
  Repository,
  Resolution,
  ResolutionAction,
  Spend,
  Summary,
  Job,
  Team,
  TeamList,
  TeamRole,
  TeachingOverview,
  Trust,
} from "./types";

const TOKEN_KEY = "ido.apiKey";

/** Shown when fetch() itself fails: no HTTP answer reached the page. Ad-blocking extensions
 * cause this as often as a real outage, so the message says so. */
export const NETWORK_MESSAGE =
  "The request was blocked or the server could not be reached. A browser extension such as an ad blocker can cause this.";

/** Request paths the dashboard calls. They must not contain words that ad-block lists match
 * (metrics, analytics, track, ads, beacon...): the summary and benchmark used to live under
 * /metrics and were blocked in real browsers. Tested in src/test/api.test.ts. */
export const PATHS = {
  summary: "/stats/summary",
  benchmark: "/stats/benchmark",
  spend: "/stats/spend",
  acceptance: "/stats/acceptance",
  overview: "/stats/overview",
  trust: "/stats/trust",
  concepts: "/concepts",
  teaching: "/teaching/overview",
  teachingExport: "/teaching/overview/export",
  benchLatest: "/api/eval/bench/latest",
  realSummary: "/api/eval/real/summary",
} as const;

export const API_BASE: string = (import.meta.env.VITE_IDO_API_BASE ?? "").replace(/\/$/, "");

export class ApiError extends Error {
  status: number;
  code: string;
  requestId: string | null;

  constructor(status: number, code: string, message: string, requestId: string | null) {
    super(message);
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

export function getToken(): string | null {
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage blocked: the session simply will not persist */
  }
}

type Query = Record<string, string | number | boolean | null | undefined>;

function qs(query?: Query): string {
  if (!query) return "";
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
  }
  const s = params.toString();
  return s ? `?${s}` : "";
}

export async function request<T>(
  path: string,
  options: { method?: string; query?: Query; body?: unknown; token?: string | null } = {},
): Promise<T> {
  const token = options.token === undefined ? getToken() : options.token;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  let resp: Response;
  try {
    resp = await fetch(`${API_BASE}/api/v1${path}${qs(options.query)}`, {
      method: options.method ?? "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", NETWORK_MESSAGE, null);
  }
  const text = await resp.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!resp.ok) {
    const err = (data as { error?: { code?: string; message?: string; requestId?: string } } | null)
      ?.error;
    throw new ApiError(
      resp.status,
      err?.code ?? "HTTP_ERROR",
      err?.message ?? `Request failed (${resp.status}).`,
      err?.requestId ?? resp.headers.get("x-request-id"),
    );
  }
  return data as T;
}

/** A public, read-only results file (no API key; not under /api/v1).
 * Resolves to null when nothing has been measured yet (404). */
async function publicResults<T>(path: string): Promise<T | null> {
  let resp: Response;
  try {
    resp = await fetch(`${API_BASE}${path}`, { headers: { Accept: "application/json" } });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", NETWORK_MESSAGE, null);
  }
  if (resp.status === 404) return null;
  if (!resp.ok) throw new ApiError(resp.status, "HTTP_ERROR", `Request failed (${resp.status}).`, null);
  return (await resp.json()) as T;
}

/** The synthetic benchmark (bench_v1, 45 cases): latest measured result per configuration. */
export const benchLatest = () => publicResults<BenchLatest>(PATHS.benchLatest);

/** The real-world benchmark (real_v1, 87 real pull requests): one entry per measured run. */
export const realSummary = () => publicResults<RealSummary>(PATHS.realSummary);

/** Which sign-in methods the server offers. An older server without the endpoint (404) or a
 * failed call means "API key only": the GitHub button simply stays hidden. */
export async function authMethods(): Promise<AuthMethods> {
  try {
    const m = await request<AuthMethods>("/auth/methods", { token: null });
    return { apiKey: true, github: m.github === true, githubStartUrl: m.githubStartUrl ?? null };
  } catch {
    return { apiKey: true, github: false, githubStartUrl: null };
  }
}

const VERIFIER_KEY = "ido.oauthVerifier";

function b64url(bytes: Uint8Array): string {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Start "Sign in with GitHub" from this tab: keep a random verifier in this tab's
 * sessionStorage and send only its SHA-256 to the API. The one-time code GitHub's callback
 * returns works only with the verifier, so a code sent from elsewhere is useless. */
export async function githubSignInUrl(startHref: string): Promise<string> {
  const verifier = b64url(crypto.getRandomValues(new Uint8Array(32)));
  sessionStorage.setItem(VERIFIER_KEY, verifier); // throws if storage is blocked
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  const sep = startHref.includes("?") ? "&" : "?";
  return `${startHref}${sep}binding=${b64url(new Uint8Array(digest))}`;
}

/** The verifier saved by githubSignInUrl, removed as it is read (single use). */
export function takeOAuthVerifier(): string | null {
  try {
    const v = sessionStorage.getItem(VERIFIER_KEY);
    sessionStorage.removeItem(VERIFIER_KEY);
    return v;
  } catch {
    return null;
  }
}

/** Full URL of "Sign in with GitHub" (a top-level navigation, not a fetch). */
export function githubStartHref(methods: AuthMethods): string | null {
  const path = methods.githubStartUrl;
  // Only a path on the Ido API itself: never navigate to a host named in a response.
  if (!methods.github || !path || !path.startsWith("/api/") || path.startsWith("//")) return null;
  return `${API_BASE}${path}`;
}

/** The faculty view as a CSV file. The API key travels only in the Authorization header, so
 * the file is fetched here and handed to the browser as a download (never a URL with the key). */
export async function downloadTeachingCsv(query: Query): Promise<void> {
  const token = getToken();
  let resp: Response;
  try {
    resp = await fetch(`${API_BASE}/api/v1${PATHS.teachingExport}${qs(query)}`, {
      headers: { Accept: "text/csv", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", NETWORK_MESSAGE, null);
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, "HTTP_ERROR", `Export failed (${resp.status}).`, resp.headers.get("x-request-id"));
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `ido-teaching-${new Date().toISOString().slice(0, 10)}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export const api = {
  me: (token?: string) => request<Me>("/me", { token }),
  githubExchange: (code: string, verifier: string) =>
    request<GitHubSession>("/auth/github/exchange", {
      method: "POST",
      body: { code, verifier },
      token: null,
    }),
  signOut: (token: string) => request<{ revoked: boolean }>("/auth/sign-out", { method: "POST", token }),
  summary: () => request<Summary>(PATHS.summary),
  /** Query: q, active, sort ("name" default | "activity": most recently reviewed first, then name),
   * withPullRequests (true: only repositories Ido has reviewed a PR in), page, perPage. */
  repositories: (query?: Query) => request<Paged<Repository>>("/repositories", { query }),
  /** Query: repositoryId, state (open|closed), q, sort ("newest" = first seen, the default, stable |
   * "updated"), review ("reviewed" | "in_progress" | "failed" | "not_reviewed"), severity
   * (critical|high|medium|low: has at least one), hasFindings (true|false), page, perPage. */
  pullRequests: (query?: Query) => request<Paged<PullRequest>>("/pull-requests", { query }),
  pullRequest: (id: number) => request<PullRequestDetail>(`/pull-requests/${id}`),
  findings: (prId: number, query?: Query) =>
    request<Paged<Finding>>(`/pull-requests/${prId}/findings`, { query }),
  prAudit: (prId: number, query?: Query) =>
    request<Paged<AuditEvent>>(`/pull-requests/${prId}/audit`, { query }),
  reanalyze: (prId: number) =>
    request<{ status: string; job: Job }>(`/pull-requests/${prId}/reanalyze`, { method: "POST" }),
  resolutions: (findingId: number) =>
    request<{ data: Resolution[] }>(`/findings/${findingId}/resolutions`),
  resolve: (findingId: number, resolution: ResolutionAction, reason: string) =>
    request<{ finding: Finding; resolution: Resolution }>(`/findings/${findingId}/resolve`, {
      method: "POST",
      body: { resolution, reason },
    }),
  /** Query: page, perPage, action (comma-separated list allowed), actor, actorKind ("person" | "ido"),
   * repositoryId, pullRequestId, since / until (YYYY-MM-DD, UTC, inclusive). */
  audit: (query?: Query) => request<Paged<AuditEvent>>("/audit-events", { query }),
  auditFacets: (query?: Query) => request<AuditFacets>("/audit-events/facets", { query }),
  repository: (id: number) => request<Repository>(`/repositories/${id}`),
  /** Query: repositoryId, status, severity, category, q, page, perPage. */
  allFindings: (query?: Query) => request<Paged<Finding>>("/findings", { query }),
  overview: (days: number) => request<Overview>(PATHS.overview, { query: { days } }),
  benchmark: (query?: Query) => request<Benchmark>(PATHS.benchmark, { query }),
  spend: (days: number) => request<Spend>(PATHS.spend, { query: { days } }),
  acceptance: (days: number) => request<Acceptance>(PATHS.acceptance, { query: { days } }),
  trust: (days: number) => request<Trust>(PATHS.trust, { query: { days } }),
  /** The concept glossary is public: students arrive from a link in a PR comment, signed out. */
  concepts: () => request<{ data: Concept[] }>(PATHS.concepts, { token: null }),
  teaching: (query: Query) => request<TeachingOverview>(PATHS.teaching, { query }),
  benchLatest,
  realSummary,
  teams: () => request<TeamList>("/teams"),
  team: (id: number) => request<Team>(`/teams/${id}`),
  invite: (teamId: number, login: string, role: TeamRole) =>
    request<{ id: number }>(`/teams/${teamId}/invites`, { method: "POST", body: { login, role } }),
  revokeInvite: (teamId: number, inviteId: number) =>
    request<{ ok: boolean }>(`/teams/${teamId}/invites/${inviteId}/revoke`, { method: "POST" }),
  removeMember: (teamId: number, userId: number) =>
    request<{ ok: boolean }>(`/teams/${teamId}/members/${userId}/remove`, { method: "POST" }),
  setCovered: (teamId: number, repositoryIds: number[]) =>
    request<{ ok: boolean }>(`/teams/${teamId}/covered-repositories`, {
      method: "POST",
      body: { repositoryIds },
    }),
  checkout: (teamId: number, currency: "INR" | "USD", seats: number) =>
    request<{ url: string; provider: string; testMode: boolean }>(`/teams/${teamId}/billing/checkout`, {
      method: "POST",
      body: { currency, seats },
    }),
  changeSeats: (teamId: number, seats: number) =>
    request<{ ok: boolean; message: string }>(`/teams/${teamId}/billing/seats`, {
      method: "POST",
      body: { seats },
    }),
  resumePlan: (teamId: number) =>
    request<{ ok: boolean; message: string; url: string | null }>(`/teams/${teamId}/billing/resume`, {
      method: "POST",
    }),
  confirmMember: (teamId: number, inviteId: number) =>
    request<{ ok: boolean }>(`/teams/${teamId}/invites/${inviteId}/confirm`, { method: "POST" }),
  cancelPlan: (teamId: number) =>
    request<{ ok: boolean; message: string }>(`/teams/${teamId}/billing/cancel`, { method: "POST" }),
};
