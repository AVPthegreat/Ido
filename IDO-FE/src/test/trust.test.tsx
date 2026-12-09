import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import App from "../App";
import { setToken } from "../api";
import { duration } from "../pages/Trust";
import { ME, mockFetch } from "./fixtures";
import type { Trust } from "../types";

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

const EMPTY: Trust = {
  scope: "all",
  days: 30,
  windowStartUtc: "2026-11-10",
  generatedAtUtc: "2026-12-09T10:00:00Z",
  findings: {
    posted: 0,
    bySeverity: {},
    proof: {
      serious: 0,
      proven: 0,
      notProven: 0,
      error: 0,
      skipped: 0,
      timeBudgetStopped: 0,
      notAttempted: 0,
      skippedByReason: { sandboxUnavailable: 0, budget: 0, noRunner: 0, other: 0 },
      humanVerdicts: { accepted: 0, dismissed: 0, rejected: 0, decided: 0 },
      precision: null,
    },
  },
  silence: { reviewedPullRequests: 0, silentPullRequests: 0, silentShare: null, postedReviews: 0, nothingFoundReviews: 0, incompleteReviews: 0 },
  cost: { aiReviews: 0, totalUsd: 0, medianUsd: null, timeToFirstComment: { count: 0, p50Minutes: null, p90Minutes: null } },
  moneyGuard: { reviewedPullRequests: 0, checkedPullRequests: 0, byLevel: { high: 0, incomplete: 0, low: 0, none: 0, other: 0 } },
};

const FULL: Trust = {
  ...EMPTY,
  findings: {
    posted: 10,
    bySeverity: { high: 7, critical: 2, medium: 1 },
    proof: {
      ...EMPTY.findings.proof,
      serious: 9,
      proven: 3,
      notProven: 1,
      error: 1,
      skipped: 2,
      timeBudgetStopped: 1,
      notAttempted: 1,
      skippedByReason: { sandboxUnavailable: 1, budget: 1, noRunner: 0, other: 0 },
      humanVerdicts: { accepted: 1, dismissed: 0, rejected: 1, decided: 2 },
      precision: 0.5,
    },
  },
  silence: { reviewedPullRequests: 4, silentPullRequests: 3, silentShare: 0.75, postedReviews: 6, nothingFoundReviews: 3, incompleteReviews: 2 },
  // reviews ran, but no spend row and no review_posted event: "not measured", never 0
  cost: { aiReviews: 0, totalUsd: 0, medianUsd: null, timeToFirstComment: { count: 0, p50Minutes: null, p90Minutes: null } },
  moneyGuard: { reviewedPullRequests: 4, checkedPullRequests: 3, byLevel: { high: 1, incomplete: 0, low: 1, none: 0, other: 1 } },
};

describe("trust page", () => {
  it("shows each number with its source, and 'not measured' where nothing is stored", async () => {
    const m = signedIn((url) => (url.pathname === "/api/v1/stats/trust" ? { body: FULL } : undefined));
    window.location.hash = "#/trust";
    render(<App />);
    const proven = await screen.findByText("Proven (failing test attached)");
    const tile = proven.closest("div")!;
    expect(within(tile).getByText("3")).toBeTruthy();
    expect(within(tile).getByRole("link", { name: /How it is counted/ }).getAttribute("href")).toMatch(
      /docs\/trust\.md#proof-outcomes$/,
    );
    expect(screen.getByText("50%")).toBeTruthy(); // proof precision
    expect(screen.getByText("75%")).toBeTruthy(); // silent share
    // incomplete reviews are their own tile, never folded into "Nothing found"
    const incomplete = screen.getByText("Incomplete reviews").closest("div")!;
    expect(within(incomplete).getByText("2")).toBeTruthy();
    expect(within(incomplete).getByText(/Not counted as “Nothing found” or as no inline comments/)).toBeTruthy();
    expect(within(incomplete).getByRole("link", { name: /How it is counted/ }).getAttribute("href")).toMatch(
      /docs\/trust\.md#incomplete-reviews$/,
    );
    expect(screen.getAllByText("not measured")).toHaveLength(4); // median, p50, p90, and the h2h benchmark cost
    expect(screen.getByRole("row", { name: /Skipped: sandbox unavailable 1/ })).toBeTruthy();
    expect(screen.getByText("Run pending.")).toBeTruthy();
    // block 2 says what it measures, and where the clean-PR false-alarm rate lives
    expect(screen.getByRole("heading", { name: /Pull requests with no inline comments/ })).toBeTruthy();
    expect(screen.queryByText(/Silence on clean pull requests/)).toBeNull();
    expect(screen.getByText(/known-clean pull requests that still got a comment is in the Benchmarks block/)).toBeTruthy();
    // time to first comment: from queueing the job, not the webhook or the PR opening
    expect(screen.getByText(/from Ido queueing the review job that posted/)).toBeTruthy();
    expect(screen.queryByText(/webhook reaching Ido/)).toBeNull();
    // money guard: the rule level is labelled as such; unknown levels get their own row
    expect(screen.getByRole("row", { name: /^High.*rules only; the posted summary may be higher.*1$/ })).toBeTruthy();
    expect(screen.getByRole("row", { name: /^Other \/ unknown.*1$/ })).toBeTruthy();
    // every tile carries a source link
    expect(screen.getAllByRole("link", { name: /How it is counted/ }).length).toBeGreaterThanOrEqual(11);

    fireEvent.click(screen.getByRole("button", { name: "90 days" }));
    await screen.findByText("Proven (failing test attached)");
    const days = m.calls.filter((c) => c.url.pathname === "/api/v1/stats/trust").map((c) => c.url.searchParams.get("days"));
    expect(days).toContain("30");
    expect(days).toContain("90");
  });

  it("has an empty state, and still shows the static benchmarks", async () => {
    signedIn((url) => (url.pathname === "/api/v1/stats/trust" ? { body: EMPTY } : undefined));
    window.location.hash = "#/trust";
    render(<App />);
    expect(await screen.findByText("No reviews yet in the last 30 days")).toBeTruthy();
    expect(screen.queryByText("Findings posted")).toBeNull();
    expect(screen.getByRole("link", { name: "eval/results/real_v2/summary.json" })).toBeTruthy();
  });

  it("shows an error with a retry", async () => {
    signedIn((url) =>
      url.pathname === "/api/v1/stats/trust"
        ? { status: 500, body: { error: { code: "INTERNAL", message: "boom", requestId: "req_1" } } }
        : undefined,
    );
    window.location.hash = "#/trust";
    render(<App />);
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("formats durations", () => {
    expect(duration(null)).toBe("not measured");
    expect(duration(0.5)).toBe("30 s");
    expect(duration(4)).toBe("4.0 min");
    expect(duration(180)).toBe("3.0 h");
  });
});
