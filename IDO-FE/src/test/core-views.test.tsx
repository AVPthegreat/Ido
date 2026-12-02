import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "../App";
import { setToken } from "../api";
import { ME, mockFetch, PR, REPO } from "./fixtures";
import type { AuditEvent, PullRequest, PullRequestDetail } from "../types";

afterEach(() => vi.unstubAllGlobals());

function signedIn(handler: Parameters<typeof mockFetch>[0]) {
  setToken("ido_abcdefghij_secretsecretsecret");
  const m = mockFetch((url, init) => {
    if (url.pathname === "/api/v1/me") return { body: ME };
    return handler(url, init);
  });
  vi.stubGlobal("fetch", m.fn);
  return m;
}

const paged = <T,>(data: T[], perPage = 25) => ({
  data,
  pagination: { page: 1, perPage, total: data.length, totalPages: 1 },
});

const NO_FINDINGS = { total: 0, open: 0, resolved: 0, dismissed: 0, falsePositive: 0, bySeverity: {}, byCategory: {}, bySource: {} };

function pr(id: number, repo: { id: number; fullName: string }, extra: Partial<PullRequest> = {}): PullRequest {
  const { jobs: _j, latestReview: _l, ...base } = PR;
  return { ...base, id, number: id, title: `PR ${id}`, repository: repo, ...extra };
}

describe("pull request list", () => {
  it("sends the filters from the address and groups rows by repository without breaking the order", async () => {
    const a = { id: 1, fullName: "acme/api" };
    const b = { id: 2, fullName: "acme/web" };
    const m = signedIn((url) => {
      if (url.pathname === "/api/v1/repositories") return { body: paged([REPO], 100) };
      if (url.pathname === "/api/v1/pull-requests")
        return {
          body: paged([
            pr(11, a, { latestReviewMode: "static_only_budget", reviewCount: 2, findingCounts: NO_FINDINGS, firstSeenAt: new Date().toISOString() }),
            pr(12, b, { latestReviewMode: "ai", reviewCount: 1, findingCounts: NO_FINDINGS }),
            pr(13, a),
          ]),
        };
      return undefined;
    });
    window.location.hash = "#/pulls?review=reviewed&findings=high&state=open&sort=updated&q=refund";
    render(<App />);
    expect(await screen.findByText(/3 pull requests match/)).toBeTruthy();
    const call = m.calls.find((c) => c.url.pathname === "/api/v1/pull-requests")!;
    const p = call.url.searchParams;
    expect([p.get("review"), p.get("severity"), p.get("state"), p.get("sort"), p.get("q")]).toEqual([
      "reviewed",
      "high",
      "open",
      "updated",
      "refund",
    ]);
    const repos = m.calls.find((c) => c.url.pathname === "/api/v1/repositories")!.url.searchParams;
    expect(repos.get("sort")).toBe("activity");
    expect(repos.get("withPullRequests")).toBe("true");

    // newest first is kept: acme/api (11), acme/web (12), acme/api again (13)
    const sections = screen.getAllByRole("region", { name: /pull requests$/ });
    expect(sections.map((s) => s.getAttribute("aria-label"))).toEqual([
      "acme/api pull requests",
      "acme/web pull requests",
      "acme/api pull requests",
    ]);
    const api = sections[0];
    expect(within(api).getAllByRole("listitem")).toHaveLength(1);
    expect(within(api).getByText("Static tools only: cost cap")).toBeTruthy();
    expect(within(api).getByText(/first seen/)).toBeTruthy();
    const web = screen.getByRole("region", { name: "acme/web pull requests" });
    expect(within(web).getByText("Clean")).toBeTruthy();
    expect(within(web).getByText("AI review")).toBeTruthy();
  });

  it("defaults to newest first and changes a filter through the address", async () => {
    const m = signedIn((url) => {
      if (url.pathname === "/api/v1/repositories") return { body: paged([REPO], 100) };
      if (url.pathname === "/api/v1/pull-requests") return { body: paged([pr(11, REPO)]) };
      return undefined;
    });
    window.location.hash = "#/pulls";
    render(<App />);
    expect(await screen.findByText(/1 pull request matches/)).toBeTruthy();
    expect(m.calls.find((c) => c.url.pathname === "/api/v1/pull-requests")!.url.searchParams.get("sort")).toBe("newest");
    fireEvent.change(screen.getByLabelText("Findings"), { target: { value: "clean" } });
    await waitFor(() => expect(window.location.hash).toBe("#/pulls?findings=clean"));
    await waitFor(() =>
      expect(m.calls.some((c) => c.url.pathname === "/api/v1/pull-requests" && c.url.searchParams.get("hasFindings") === "false")).toBe(true),
    );
  });
});

describe("pull request detail answers first", () => {
  const review = {
    id: 5,
    commitSha: "abc1234def",
    status: "posted",
    pipeline: "multi",
    summary: "## Ido review\nNo problems found.",
    commentId: 99,
    createdAt: new Date().toISOString(),
  };

  function open(detail: PullRequestDetail) {
    signedIn((url) => {
      if (url.pathname === "/api/v1/pull-requests/1") return { body: detail };
      if (url.pathname === "/api/v1/pull-requests/1/findings") return { body: paged([]) };
      return undefined;
    });
    window.location.hash = "#/pulls/1";
    render(<App />);
  }

  it("says Clean on a clean PR, with no zero boxes", async () => {
    open({ ...PR, findingCounts: NO_FINDINGS, reviewCount: 3, latestReview: { ...review, mode: "ai" } });
    expect(
      await screen.findByText(/Ido reviewed this pull request 3 times\. Clean: Ido found no bugs in the latest review, and posted a comment on GitHub saying so\./),
    ).toBeTruthy();
    expect(screen.queryByText("Agent findings")).toBeNull();
    expect(screen.queryByText("Static-tool findings")).toBeNull();
    expect(screen.queryByText("Latest review summary")).toBeNull();
    expect(screen.getByText("What Ido posted on GitHub")).toBeTruthy();
    // the empty Findings section starts collapsed
    expect(screen.getByRole("button", { name: /Findings/ }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByLabelText("Group by")).toBeNull();
  });

  it("explains a static-only latest review and its reason", async () => {
    open({
      ...PR,
      findingCounts: NO_FINDINGS,
      latestReview: { ...review, mode: "static_only_budget", modeReason: "Today's cost cap ($1.00) was reached." },
      reviews: [
        {
          id: 5,
          commitSha: "abc1234def",
          status: "posted",
          pipeline: "static",
          mode: "static_only_budget",
          modeReason: "Today's cost cap ($1.00) was reached.",
          findingCount: 0,
          bySeverity: {},
          commentPosted: true,
          createdAt: new Date().toISOString(),
          costUsd: 0,
        },
      ],
    });
    expect(await screen.findByText(/Ido reviewed this pull request once\. The latest review found no issues\./)).toBeTruthy();
    expect(screen.getByText(/Today's cost cap \(\$1\.00\) was reached\. The AI did not read this change/)).toBeTruthy();
    expect(screen.queryByText(/Clean:/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Review history/ }));
    const table = screen.getByRole("table", { name: "Reviews, newest first" });
    expect(within(table).getByText("Static tools only: cost cap")).toBeTruthy();
    expect(within(table).getByText("free")).toBeTruthy();
  });

  it("states the findings in one sentence when there are some", async () => {
    open({ ...PR, latestReview: { ...review } });
    expect(
      await screen.findByText(/The latest review found 2 issues \(1 critical, 1 high\) and posted them as comments on GitHub\./),
    ).toBeTruthy();
    expect(screen.getByText(/Found by AI agents \(1\) and static tools \(1\)/)).toBeTruthy();
  });
});

describe("repository detail", () => {
  it("shows health, its pull requests and the audit link", async () => {
    const m = signedIn((url) => {
      if (url.pathname === "/api/v1/repositories/1")
        return { body: { ...REPO, reviewCount: 9, lastReviewAt: new Date().toISOString(), openBySeverity: { high: 2, low: 1 } } };
      if (url.pathname === "/api/v1/repositories") return { body: paged([REPO], 100) };
      if (url.pathname === "/api/v1/pull-requests") return { body: paged([pr(11, REPO)]) };
      if (url.pathname === "/api/v1/findings") return { body: paged([]) };
      return undefined;
    });
    window.location.hash = "#/repositories/1";
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "ido-demo/payments-api" })).toBeTruthy();
    expect(screen.getByText("Reviews run")).toBeTruthy();
    expect(screen.getByText("9")).toBeTruthy();
    expect(screen.getByLabelText("2 high")).toBeTruthy();
    expect(await screen.findByRole("link", { name: "PR 11" })).toBeTruthy();
    expect(m.calls.find((c) => c.url.pathname === "/api/v1/pull-requests")!.url.searchParams.get("repositoryId")).toBe("1");
    expect(screen.getAllByRole("link", { name: /audit trail/i }).some((l) => l.getAttribute("href") === "#/audit?repo=1")).toBe(true);
  });

  it("falls back to the repository list on an older API", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/repositories") return { body: paged([REPO], 100) };
      if (url.pathname === "/api/v1/pull-requests") return { body: paged([]) };
      return undefined;
    });
    window.location.hash = "#/repositories/1";
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "ido-demo/payments-api" })).toBeTruthy();
    expect(screen.getByText("Last activity")).toBeTruthy();
  });

  it("repository cards open the repository page", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/summary") return { status: 503, body: { error: { code: "X", message: "down" } } };
      if (url.pathname === "/api/v1/repositories") return { body: paged([REPO], 20) };
      return undefined;
    });
    window.location.hash = "#/repositories";
    render(<App />);
    const link = await screen.findByRole("link", { name: "ido-demo/payments-api" });
    expect(link.getAttribute("href")).toBe("#/repositories/1");
  });
});

describe("audit trail", () => {
  const ev = (id: number, action: string, context?: AuditEvent["context"]): AuditEvent => ({
    id,
    occurredAt: new Date().toISOString(),
    actor: action.startsWith("finding_") ? "user:meera" : "ido-worker",
    action,
    entityType: "review_job",
    entityId: "x",
    jobId: null,
    payload: {},
    ...(context === undefined ? {} : { context }),
  });
  const ctx = {
    repositoryId: 1,
    repositoryFullName: "acme/api",
    pullRequestId: 7,
    pullRequestNumber: 12,
    pullRequestTitle: "Add refunds",
  };

  it("groups events by repository and pull request, with plain names", async () => {
    const m = signedIn((url) => {
      if (url.pathname === "/api/v1/audit-events/facets")
        return { body: { actions: [{ action: "budget_exceeded", count: 4 }, { action: "job_started", count: 9 }], actors: [], firstAt: null, lastAt: null } };
      if (url.pathname === "/api/v1/repositories") return { body: paged([REPO], 100) };
      if (url.pathname === "/api/v1/audit-events")
        return { body: paged([ev(1, "budget_exceeded", ctx), ev(2, "finding_dismissed", ctx), ev(3, "installation_created", null)], 50) };
      return undefined;
    });
    window.location.hash = "#/audit";
    render(<App />);
    const repo = await screen.findByRole("region", { name: "acme/api" });
    expect(within(repo).getByRole("link", { name: "Add refunds #12" }).getAttribute("href")).toBe("#/pulls/7");
    expect(within(repo).getByText("Daily AI cost cap reached")).toBeTruthy();
    expect(within(repo).getByText("Dismissed a finding")).toBeTruthy();
    const loose = screen.getByRole("region", { name: "Not tied to a pull request" });
    expect(within(loose).getByText("App installed on GitHub")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "g:limits" } });
    await waitFor(() =>
      expect(m.calls.some((c) => c.url.pathname === "/api/v1/audit-events" && c.url.searchParams.get("action") === "budget_exceeded")).toBe(true),
    );
    expect(window.location.hash).toBe("#/audit?type=g%3Alimits");
  });

  it("shows a flat list when the API sends no context and has no facets", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/repositories") return { body: paged([REPO], 100) };
      if (url.pathname === "/api/v1/audit-events") return { body: paged([ev(1, "job_started"), ev(2, "review_posted")], 50) };
      return undefined;
    });
    window.location.hash = "#/audit";
    render(<App />);
    const list = await screen.findByRole("list", { name: "Audit events, newest first" });
    expect(within(list).getByText("Review started")).toBeTruthy();
    expect(within(list).getByText("Review posted on GitHub")).toBeTruthy();
    expect(screen.queryByText("Not tied to a pull request")).toBeNull();
  });
});
