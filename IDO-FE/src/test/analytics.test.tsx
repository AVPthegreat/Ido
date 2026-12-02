import { describe, expect, it, vi, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "../App";
import { setToken } from "../api";
import { ME, mockFetch, SUMMARY } from "./fixtures";
import type { Overview, OverviewDay } from "../types";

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

const oday = (date: string, o: Partial<OverviewDay> = {}): OverviewDay => ({
  date,
  reviews: 0,
  aiReviews: 0,
  staticOnlyReviews: 0,
  skippedReviews: 0,
  findings: 0,
  critical: 0,
  high: 0,
  medium: 0,
  low: 0,
  costUsd: 0,
  medianMinutesToReview: null,
  ...o,
});

const OVERVIEW: Overview = {
  scope: "all",
  days: 30,
  windowStartUtc: "2026-11-03",
  generatedAtUtc: "2026-12-02T10:00:00Z",
  totals: {
    repositories: 103,
    activeRepositories: 7,
    pullRequests: 493,
    pullRequestsReviewed: 493,
    reviews: 724,
    findings: 310,
    openFindings: 17,
    costUsd: 10.43,
    cleanPullRequests: 120,
  },
  reviewModes: { total: 724, ai: 231, staticOnlyBudget: 257, staticOnlyOversized: 236, staticOnlyOther: 0, skipped: 0 },
  daily: [
    oday("2026-11-12"),
    oday("2026-11-13", { reviews: 300, aiReviews: 100, staticOnlyReviews: 200, findings: 120, critical: 4, high: 20, medium: 60, low: 36, costUsd: 4, medianMinutesToReview: 3.5 }),
    oday("2026-11-14", { reviews: 424, aiReviews: 131, staticOnlyReviews: 293, findings: 190, critical: 6, high: 30, medium: 90, low: 64, costUsd: 6.43, medianMinutesToReview: 4 }),
  ],
  findingsBySeverity: { critical: 10, high: 50, medium: 150, low: 100 },
  findingsByCategory: [{ category: "security", count: 120 }],
  topRepositories: [
    { repositoryId: 7, fullName: "acme/payments", pullRequests: 80, reviews: 120, findings: 90, critical: 5, high: 20, openFindings: 4, costUsd: 3.2 },
  ],
  notableFindings: [
    {
      findingId: 99,
      key: "F-CRIT1",
      title: "Refund amount trusted from the client",
      severity: "critical",
      category: "security",
      repositoryId: 7,
      repository: "acme/payments",
      pullRequestId: 55,
      pullRequestNumber: 12,
      pullRequestTitle: "Refunds",
      filePath: "app/refunds.py",
      lineStart: 40,
      createdAt: "2026-11-14T10:00:00Z",
    },
  ],
  timeToReview: { count: 700, p50Minutes: 3.8, p90Minutes: 12 },
  spendTrackingSince: "2026-11-13",
  firstReviewAt: "2026-11-13",
};

describe("overview", () => {
  it("renders the KPIs, the review-mode story, the charts and links", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/overview") return { body: OVERVIEW };
      return undefined;
    });
    window.location.hash = "#/";
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeTruthy();
    expect(await screen.findByText("Ido started reviewing on 13 Nov 2026")).toBeTruthy();
    expect(screen.getByText("PRs reviewed")).toBeTruthy();
    expect(screen.getByText("$10.43")).toBeTruthy();
    // the takeaway sentence, computed from reviewModes
    expect(
      screen.getByText(
        /Of 724 reviews, 231 \(32%\) ran the full AI review\. 257 stopped at the daily cost cap and 236 had diffs too large for an AI review; those ran the free static tools only\./,
      ),
    ).toBeTruthy();
    expect(screen.getByRole("img", { name: /How the 724 reviews in this period ran: AI review 231/ })).toBeTruthy();
    expect(screen.getByRole("img", { name: /Reviews per day over 30 days.*Busiest day 14 Nov with 424 reviews/ })).toBeTruthy();
    expect(screen.getByRole("img", { name: /New findings per day over 30 days: 310 in total/ })).toBeTruthy();
    expect(screen.getByRole("img", { name: /Median time to review per day/ })).toBeTruthy();
    expect(screen.getByText("3.8 min")).toBeTruthy();
    expect(screen.getByRole("link", { name: "acme/payments" }).getAttribute("href")).toBe("#/repositories/7");
    expect(screen.getByRole("link", { name: "Refund amount trusted from the client" }).getAttribute("href")).toBe("#/pulls/55");
    expect(screen.getByRole("link", { name: "Critical" }).getAttribute("href")).toBe("#/findings?severity=critical");
  });

  it("shows a tooltip on keyboard focus and a table on request", async () => {
    signedIn((url) => (url.pathname === "/api/v1/stats/overview" ? { body: OVERVIEW } : undefined));
    window.location.hash = "#/overview";
    render(<App />);
    const group = await screen.findByRole("group", { name: /Reviews per day over 30 days/ });
    fireEvent.keyDown(group, { key: "End" });
    expect(within(group).getByText("14 Nov 2026")).toBeTruthy();
    expect(within(group).getByText("424")).toBeTruthy(); // the total
    const section = screen.getByRole("region", { name: "How reviews ran, per day" });
    const summary = within(section).getByText("Show as a table");
    const details = summary.closest("details")!;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    expect(await within(section).findByRole("table")).toBeTruthy();
    expect(within(section).getByRole("cell", { name: "2026-11-14" })).toBeTruthy();
  });

  it("falls back to the summary and spend on an older API (404)", async () => {
    const m = signedIn((url) => {
      if (url.pathname === "/api/v1/stats/summary") return { body: SUMMARY };
      if (url.pathname === "/api/v1/stats/spend")
        return {
          body: {
            currency: "USD",
            scope: "all",
            days: 30,
            windowStartUtc: "2026-11-03",
            generatedAtUtc: "2026-12-02T10:00:00Z",
            today: { spent: 0, cap: 2, remaining: 2 },
            month: { spent: 1, cap: 15, remaining: 14 },
            caps: { perReviewUsd: 0.5, perReviewTokens: 250000, perInstallationDayUsd: 1 },
            reviews: { count: 2, totalUsd: 0.5, avgUsd: 0.25, medianUsd: 0.25, maxUsd: 0.3 },
            daily: [
              { date: "2026-12-01", costUsd: 0.2, calls: 2, reviews: 1 },
              { date: "2026-12-02", costUsd: 0.3, calls: 2, reviews: 1 },
            ],
            byRepository: [],
            byRoleModel: [],
            unattributedUsd: null,
          },
        };
      return undefined; // /stats/overview: 404
    });
    window.location.hash = "#/overview";
    render(<App />);
    expect(await screen.findByText("Charts need the latest Ido API; ask the operator to redeploy")).toBeTruthy();
    expect(screen.getByRole("img", { name: /Daily spend over 30 days: \$0\.50 in total/ })).toBeTruthy();
    expect(m.calls.some((c) => c.url.pathname === "/api/v1/stats/overview")).toBe(true);
  });

  it("asks for the period it shows", async () => {
    const m = signedIn((url) =>
      url.pathname === "/api/v1/stats/overview"
        ? { body: { ...OVERVIEW, days: Number(url.searchParams.get("days")) } }
        : undefined,
    );
    window.location.hash = "#/overview";
    render(<App />);
    await screen.findByText("PRs reviewed");
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    await waitFor(() =>
      expect(m.calls.some((c) => c.url.pathname === "/api/v1/stats/overview" && c.url.searchParams.get("days") === "7")).toBe(true),
    );
  });
});

describe("usage: the honest notes", () => {
  const SPEND = {
    currency: "USD",
    scope: "all",
    days: 30,
    windowStartUtc: "2026-11-03",
    generatedAtUtc: "2026-12-02T10:00:00Z",
    today: { spent: 0.4, cap: 1, remaining: 0.6 },
    month: { spent: 0.9, cap: 15, remaining: 14.1 },
    caps: { perReviewUsd: 0.5, perReviewTokens: 250000, perInstallationDayUsd: 1 },
    reviews: { count: 232, totalUsd: 10.43, avgUsd: 0.045, medianUsd: 0.03, maxUsd: 0.31 },
    daily: [
      { date: "2026-11-12", costUsd: 0, calls: 0, reviews: 0, allReviews: 0 },
      { date: "2026-11-13", costUsd: 5.1, calls: 280, reviews: 110, allReviews: 300 },
      { date: "2026-11-14", costUsd: 5.33, calls: 291, reviews: 122, allReviews: 424 },
    ],
    reviewModes: { total: 724, ai: 232, staticOnlyBudget: 257, staticOnlyOversized: 236, staticOnlyOther: 0, skipped: 0 },
    spendTrackingSince: "2026-11-13",
    firstReviewAt: "2026-11-13",
    byRepository: [
      { repositoryId: 3, fullName: "acme/web", reviews: 232, fixes: 0, calls: 571, tokens: 900000, costUsd: 10.43, avgReviewUsd: 0.045 },
    ],
    byRoleModel: [{ role: "reviewer", model: "anthropic/claude-sonnet", calls: 300, tokens: 700000, costUsd: 7.46 }],
    unattributedUsd: null,
  };

  it("explains the cap and oversized reviews, the tracking date, and why 30 and 90 days match", async () => {
    signedIn((url) => (url.pathname === "/api/v1/stats/spend" ? { body: { ...SPEND, days: Number(url.searchParams.get("days")) } } : undefined));
    window.location.hash = "#/usage";
    render(<App />);
    expect(await screen.findByText("Of 724 reviews in this period only 232 used the AI")).toBeTruthy();
    expect(
      screen.getByText(/257 stopped at the daily cost cap \(\$1\.00 per installation per day\), 236 were too large for an AI review\./),
    ).toBeTruthy();
    expect(screen.getByText(/which is why the bill is small/)).toBeTruthy();
    expect(screen.getByText("Spend tracking started on 13 Nov 2026")).toBeTruthy();
    expect(screen.getByText("30 and 90 days show the same numbers")).toBeTruthy();
    expect(screen.getAllByText("Not affected by the period")).toHaveLength(2);
    // days before tracking began read "not tracked", never $0
    expect(screen.getByRole("img", { name: /Daily spend over 3 days: \$10\.43 in total, highest day 14 Nov/ })).toBeTruthy();
    expect(screen.getByRole("img", { name: /Reviews per day over 30 days: 724 in total, 232 of them with the AI/ })).toBeTruthy();
    expect(screen.getByRole("link", { name: "acme/web" }).getAttribute("href")).toBe("#/repositories/3");

    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    await waitFor(() => expect(screen.queryByText("30 and 90 days show the same numbers")).toBeNull());
  });
});

describe("acceptance: honest rates", () => {
  const counts = (o: Partial<Record<string, number>> = {}) => {
    const c = { open: 0, fixed: 0, accepted: 0, dismissed: 0, rejected: 0, ignored: 0, ...o };
    const decided = c.fixed + c.accepted + c.dismissed + c.rejected + c.ignored;
    return {
      ...c,
      posted: decided + c.open,
      decided,
      acceptanceRate: decided ? (c.accepted + c.fixed) / decided : null,
      dismissalRate: decided ? (c.dismissed + c.rejected) / decided : null,
    };
  };
  const ACC = {
    scope: "all",
    days: 30,
    windowStartUtc: "2026-11-03",
    generatedAtUtc: "2026-12-02T10:00:00Z",
    totals: counts({ ignored: 102, open: 17 }),
    byRepository: [],
    byCategory: [],
    bySeverity: [{ severity: "high", ...counts({ ignored: 40, open: 5 }) }],
    byAgent: [],
    daily: [
      { date: "2026-11-13", ...counts({ ignored: 60 }) },
      { date: "2026-11-14", ...counts({ ignored: 42, open: 17 }) },
    ],
    pullRequests: [
      { pullRequestId: 55, number: 12, title: "Refunds", repository: "acme/payments", lastPostedAt: "2026-11-14T10:00:00Z", ...counts({ ignored: 3 }) },
    ],
    firstPostedAt: "2026-11-13",
    recent: [],
  };

  it("explains 0% acceptance and n/a dismissal, says what fills them, and shows the PRs", async () => {
    signedIn((url) => (url.pathname === "/api/v1/stats/acceptance" ? { body: ACC } : undefined));
    window.location.hash = "#/acceptance";
    render(<App />);
    expect(await screen.findByText("Why these rates read the way they do")).toBeTruthy();
    expect(screen.getAllByText("0%").length).toBeGreaterThan(0);
    expect(screen.getByText("n/a")).toBeTruthy();
    expect(screen.getByText("No reviewer has decided a finding yet")).toBeTruthy();
    expect(screen.getByText(/Dismissal rate is n\/a because no reviewer has decided any finding yet/)).toBeTruthy();
    expect(screen.getByText(/102 were left\s+unanswered when their pull request merged or closed/)).toBeTruthy();
    expect(screen.getByText("/ido dismiss F-XXXXX reason")).toBeTruthy();
    expect(screen.getAllByText(/Findings posted from/).length).toBeGreaterThan(0);
    expect(screen.getByText(/first finding on 13 Nov 2026/)).toBeTruthy();
    expect(screen.getByRole("img", { name: /Findings posted per day over 30 days, by outcome: 119 posted/ })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Refunds" }).getAttribute("href")).toBe("#/pulls/55");
  });
});

describe("acceptance per-day chart", () => {
  it("fills days without posted findings so the time axis is true", async () => {
    const { everyDay } = await import("../pages/Acceptance");
    const c = { posted: 2, open: 2, fixed: 0, accepted: 0, dismissed: 0, rejected: 0, ignored: 0, decided: 0, acceptanceRate: null, dismissalRate: null };
    const out = everyDay("2026-11-28T00:00:00Z", 5, [{ ...c, date: "2026-11-28" }, { ...c, date: "2026-12-02" }]);
    expect(out.map((d) => [d.date, d.posted])).toEqual([
      ["2026-11-28", 2],
      ["2026-11-29", 0],
      ["2026-11-30", 0],
      ["2026-12-01", 0],
      ["2026-12-02", 2],
    ]);
  });
});
