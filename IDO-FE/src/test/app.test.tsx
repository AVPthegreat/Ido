import { describe, expect, it, vi, afterEach } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "../App";
import { setToken } from "../api";
import { FINDINGS, ME, mockFetch, PR, REPO, SUMMARY } from "./fixtures";
import type { Finding } from "../types";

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

describe("sign in", () => {
  it("shows the sign-in form, rejects a bad key, accepts a good one", async () => {
    const m = mockFetch((url, init) => {
      const auth = (init.headers as Record<string, string>).Authorization;
      if (url.pathname === "/api/v1/me")
        return auth === "Bearer good_key_123"
          ? { body: ME }
          : { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "Invalid API key.", requestId: "r" } } };
      if (url.pathname === "/api/v1/stats/summary") return { body: SUMMARY };
      if (url.pathname === "/api/v1/repositories") return { body: { data: [REPO], pagination: { page: 1, perPage: 20, total: 1, totalPages: 1 } } };
      return undefined;
    });
    vi.stubGlobal("fetch", m.fn);
    render(<App />);
    const input = screen.getByLabelText("API key");
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Paste your API key first.");

    fireEvent.change(input, { target: { value: "bad" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect((await screen.findByRole("alert")).textContent).toContain("was not accepted");

    fireEvent.change(input, { target: { value: "good_key_123" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("link", { name: "ido-demo/payments-api" })).toBeTruthy();
    expect(screen.getByText(/Webhook active/)).toBeTruthy();
    expect(screen.getByText("Demo data")).toBeTruthy();
    expect(sessionStorage.getItem("ido.apiKey")).toBe("good_key_123");
  });
});

describe("repositories", () => {
  it("shows an empty state and an error state with the request id", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/summary")
        return { status: 503, body: { error: { code: "SERVICE_UNAVAILABLE", message: "DB down", requestId: "req_42" } } };
      if (url.pathname === "/api/v1/repositories")
        return { body: { data: [], pagination: { page: 1, perPage: 20, total: 0, totalPages: 1 } } };
      return undefined;
    });
    window.location.hash = "#/repositories";
    render(<App />);
    expect(await screen.findByText("No repositories yet")).toBeTruthy();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("DB down");
    expect(alert.textContent).toContain("req_42");
  });
});

describe("pull request detail", () => {
  function setup() {
    let current: Finding[] = FINDINGS.map((f) => ({ ...f }));
    const m = signedIn((url, init) => {
      if (url.pathname === "/api/v1/pull-requests/1") return { body: PR };
      if (url.pathname === "/api/v1/pull-requests/1/findings")
        return { body: { data: current, pagination: { page: 1, perPage: 2, total: 2, totalPages: 1 } } };
      if (url.pathname === "/api/v1/findings/1/resolve") {
        const body = JSON.parse(String(init.body));
        const updated = {
          ...current[0],
          status: body.resolution,
          lastResolution: {
            id: 9,
            findingId: 1,
            resolution: body.resolution,
            previousStatus: "OPEN" as const,
            reason: body.reason,
            resolvedBy: "user:meera",
            via: "api",
            createdAt: null,
          },
        };
        current = [updated, current[1]];
        return { body: { finding: updated, resolution: updated.lastResolution } };
      }
      return undefined;
    });
    window.location.hash = "#/pulls/1";
    return m;
  }

  it("groups findings by severity and shows provenance, evidence and fix", async () => {
    setup();
    render(<App />);
    const card = (await screen.findByRole("article", { name: /SQL query built/ })) as HTMLElement;
    expect(within(card).getByText(/Agent: security-specialist/)).toBeTruthy();
    expect(within(card).getByText(/security agent · demo-model · prompt specialist-v1/)).toBeTruthy();
    expect(within(card).getByText(/order_id = " \+ order_id/)).toBeTruthy();
    expect(within(card).getByText("Suggested fix")).toBeTruthy();
    expect(within(card).getByText("confirmed")).toBeTruthy();
    expect(within(card).getByText(/flows from request.json/)).toBeTruthy();
    const tool = screen.getByRole("article", { name: /Hardcoded key found by Semgrep/ });
    expect(within(tool).getByText(/Static tool: semgrep/)).toBeTruthy();
    expect(within(tool).getByText(/rule python.secrets · CWE-798 · v1.180.0/)).toBeTruthy();
    // static/LLM fusion: one finding, every source credited
    expect(within(tool).getByText("Found by Semgrep (python.secrets, CWE-798) + Security agent")).toBeTruthy();
    // severity is text, not colour alone
    expect(screen.getByRole("region", { name: "critical findings" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "high findings" })).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "source" } });
    expect(screen.getByRole("region", { name: "Static tool: semgrep findings" })).toBeTruthy();
  });

  it("dismiss needs a reason, then records it and updates the card", async () => {
    const m = setup();
    render(<App />);
    const card = (await screen.findByRole("article", { name: /SQL query built/ })) as HTMLElement;
    fireEvent.click(within(card).getByRole("button", { name: "Dismiss" }));
    const dialog = await screen.findByRole("dialog", { hidden: true });
    fireEvent.click(within(dialog).getByRole("button", { name: "Dismiss", hidden: true }));
    expect(within(dialog).getByRole("alert", { hidden: true }).textContent).toContain("A reason is required");
    expect(m.calls.some((c) => c.url.pathname.endsWith("/resolve"))).toBe(false);

    fireEvent.change(within(dialog).getByLabelText(/Reason/, { selector: "textarea" }), {
      target: { value: "Validated upstream by the schema" },
    });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Dismiss", hidden: true }));
    });
    await waitFor(() => expect(screen.queryByRole("dialog", { hidden: true })).toBeNull());
    const post = m.calls.find((c) => c.url.pathname.endsWith("/resolve"))!;
    expect(JSON.parse(String(post.init.body))).toEqual({ resolution: "DISMISSED", reason: "Validated upstream by the schema" });
    const updated = await screen.findByRole("article", { name: /SQL query built/ });
    expect(within(updated).getByText("Dismissed")).toBeTruthy();
    expect(within(updated).getByRole("button", { name: "Reopen" })).toBeTruthy();
    expect(screen.getByText(/F-DEMQ1 is now dismissed/)).toBeTruthy();
  });

  it("hides resolve controls from a viewer", async () => {
    setToken("ido_abcdefghij_secretsecretsecret");
    const m = mockFetch((url) => {
      if (url.pathname === "/api/v1/me") return { body: { ...ME, role: "VIEWER", scopes: ["read"] } };
      if (url.pathname === "/api/v1/pull-requests/1") return { body: PR };
      if (url.pathname === "/api/v1/pull-requests/1/findings")
        return { body: { data: FINDINGS, pagination: { page: 1, perPage: 2, total: 2, totalPages: 1 } } };
      return undefined;
    });
    vi.stubGlobal("fetch", m.fn);
    window.location.hash = "#/pulls/1";
    render(<App />);
    await screen.findByRole("article", { name: /SQL query built/ });
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Re-run review/ })).toBeNull();
  });
});

describe("benchmark", () => {
  it("labels simulated runs and shows the empty state", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/benchmark")
        return url.searchParams.get("includeSimulated") === "false"
          ? { body: { targets: { f1: 0.75, falsePositiveRate: 0.15, lineGroundingAccuracy: 0.98 }, data: [], pagination: { page: 1, perPage: 10, total: 0, totalPages: 1 } } }
          : {
              body: {
                targets: { f1: 0.75, falsePositiveRate: 0.15, lineGroundingAccuracy: 0.98 },
                data: [
                  { id: 1, dataset: "tiny", model: "oracle", simulated: true, runsPerCase: 2, harnessVersion: "1", configHash: "abc", startedAt: null, finishedAt: null, metrics: { precision: 1, recall_localized: 1 } },
                ],
                pagination: { page: 1, perPage: 10, total: 1, totalPages: 1 },
              },
            };
      return undefined;
    });
    window.location.hash = "#/benchmark";
    render(<App />);
    expect(await screen.findByText("Simulated, not a model result")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("Hide simulated runs"));
    expect(await screen.findByText("No benchmark runs yet")).toBeTruthy();
  });
});

describe("bench_v1 summary", () => {
  it("shows measured configurations against the targets, and an empty state", async () => {
    const overall = {
      cases: 45, errors: 0, bugs: 37, posted: 10, tp: 8, fp: 2,
      precision: 0.8, recall: 0.216, f1: 0.34, fpr_clean_prs: 0.0, line_grounding: 1.0,
      latency_ms_p50: 2500, cost_usd_per_review: 0,
    };
    signedIn((url) => {
      if (url.pathname === "/api/eval/bench/latest")
        return {
          body: {
            schema: 1, updated_at: "2026-11-12 18:00 UTC", note: "measured only",
            configs: {
              static: { provider: "none", model: null, dataset: "bench_v1", split: "all", cases: 45, run_at: "2026-11-12 18:00 UTC", report: "r.md", overall },
            },
          },
        };
      if (url.pathname === "/api/v1/stats/benchmark")
        return { body: { targets: { f1: 0.75, falsePositiveRate: 0.15, lineGroundingAccuracy: 0.98 }, data: [], pagination: { page: 1, perPage: 10, total: 0, totalPages: 1 } } };
      return undefined;
    });
    window.location.hash = "#/benchmark";
    render(<App />);
    const row = (await screen.findByRole("rowheader", { name: /Static only \(Semgrep\/CodeQL\)/ })).closest("tr") as HTMLElement;
    expect(within(row).getByText(/34\.0%/)).toBeTruthy();
    expect(within(row).getAllByText("below target").length).toBe(1); // F1
    expect(within(row).getAllByText("meets target").length).toBe(2); // FPR, grounding
    expect(within(row).getByText("2.50 s")).toBeTruthy();
  });
});

describe("explaining the product", () => {
  it("shows How Ido works without a key, with every review step", async () => {
    vi.stubGlobal("fetch", mockFetch(() => undefined).fn);
    window.location.hash = "#/how-it-works";
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "How Ido works" })).toBeTruthy();
    for (const step of [
      "A pull request is opened",
      "Static tools scan the change",
      "AI specialists review it",
      "Every finding must show its evidence",
      "One review on the pull request",
      "People decide",
    ])
      expect(screen.getByRole("heading", { name: step })).toBeTruthy();
    expect(screen.getByText(/Never approves or merges/)).toBeTruthy();
    expect(screen.getByText("Why this dashboard")).toBeTruthy();
    expect(screen.getByRole("link", { name: /Open dashboard/ }).getAttribute("href")).toBe("/dashboard");
  });

  it("explains terms through accessible tooltips", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/summary") return { body: SUMMARY };
      if (url.pathname === "/api/v1/repositories") return { body: { data: [REPO], pagination: { page: 1, perPage: 20, total: 1, totalPages: 1 } } };
      return undefined;
    });
    window.location.hash = "#/repositories";
    render(<App />);
    const term = await screen.findByText("Dismissal rate");
    const tip = document.getElementById(term.getAttribute("aria-describedby")!)!;
    expect(tip.getAttribute("role")).toBe("tooltip");
    expect(tip.textContent).toMatch(/dismissed or marked false positive/);
    expect(term.getAttribute("tabindex")).toBe("0");
  });

  it("teaches in empty states", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/pull-requests")
        return { body: { data: [], pagination: { page: 1, perPage: 20, total: 0, totalPages: 1 } } };
      if (url.pathname === "/api/v1/repositories")
        return { body: { data: [], pagination: { page: 1, perPage: 100, total: 0, totalPages: 1 } } };
      return undefined;
    });
    window.location.hash = "#/pulls";
    render(<App />);
    expect(await screen.findByText("No pull requests yet")).toBeTruthy();
    expect(screen.getByText(/Ido reviews it automatically/)).toBeTruthy();
  });

  it("says what each decision means in the resolve dialog", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/pull-requests/1") return { body: PR };
      if (url.pathname === "/api/v1/pull-requests/1/findings")
        return { body: { data: FINDINGS, pagination: { page: 1, perPage: 2, total: 2, totalPages: 1 } } };
      return undefined;
    });
    window.location.hash = "#/pulls/1";
    render(<App />);
    const card = (await screen.findByRole("article", { name: /SQL query built/ })) as HTMLElement;
    fireEvent.click(within(card).getByRole("button", { name: "False positive" }));
    const dialog = await screen.findByRole("dialog", { hidden: true });
    expect(within(dialog).getByText("The finding is wrong: there is no problem.")).toBeTruthy();
    expect(within(dialog).getByText(/cannot be edited/)).toBeTruthy();
    // the other three choices are explained too
    for (const label of ["Resolve", "Dismiss", "Reopen"]) expect(within(dialog).getByText(label)).toBeTruthy();
  });
});

describe("real-world benchmark", () => {
  it("shows real_v1 runs apart from the synthetic set, with the external baseline marked", async () => {
    const o = (x: object) => ({ cases: 87, errors: 0, bugs: 60, clean_prs: 27, posted: 0, tp: 0, fp: 0, precision: null, recall: null, f1: null, fpr_clean_prs: null, line_grounding: null, latency_ms_p50: null, cost_usd_per_review: null, ...x });
    signedIn((url) => {
      if (url.pathname === "/api/eval/real/summary")
        return {
          body: {
            dataset: "real_v1",
            runs: [
              { label: "multi", config: "multi", what: "full pipeline", model: "sonnet, haiku", overall: o({ precision: 0.8571, recall: 0.7, f1: 0.7706, fpr_clean_prs: 0.1481, line_grounding: 1, cost_usd_per_review: 0.01317 }) },
              { label: "PR-Agent", config: "pragent", what: "PR-Agent 0.49 /review", model: "pr-agent", overall: o({ f1: 0.6627, fpr_clean_prs: 0.7037, errors: 3 }) },
            ],
          },
        };
      if (url.pathname === "/api/v1/stats/benchmark")
        return { body: { targets: { f1: 0.75, falsePositiveRate: 0.15, lineGroundingAccuracy: 0.98 }, data: [], pagination: { page: 1, perPage: 10, total: 0, totalPages: 1 } } };
      return undefined;
    });
    window.location.hash = "#/benchmark";
    render(<App />);
    expect(await screen.findByText("Real-world (87 real PRs)")).toBeTruthy();
    expect(screen.getByText("Synthetic (45 cases)")).toBeTruthy();
    const multi = (await screen.findByRole("rowheader", { name: /Multi-agent \(default routing\)/ })).closest("tr") as HTMLElement;
    expect(within(multi).getByText(/77\.1%/)).toBeTruthy();
    expect(within(multi).getByText(/14\.8%/)).toBeTruthy();
    expect(within(multi).getAllByText("meets target").length).toBe(3);
    // the static comparison table above also has PR-Agent rows: look inside the live real_v1 section
    const live = screen.getByRole("region", { name: "Real open-source pull requests (real_v1)" });
    const pra = within(live).getByRole("rowheader", { name: /PR-Agent/ }).closest("tr") as HTMLElement;
    expect(within(pra).getByText("External baseline")).toBeTruthy();
    expect(within(pra).getByText(/70\.4%/)).toBeTruthy();
    expect(within(pra).getByText("3 error(s)")).toBeTruthy();
    // the synthetic section has no data in this test and says so
    expect(await screen.findByText("No measured benchmark yet")).toBeTruthy();
  });
});

describe("public benchmark", () => {
  it("opens without a key and never calls the key-only API", async () => {
    const m = mockFetch((url) =>
      url.pathname === "/api/eval/real/summary" ? { body: { dataset: "real_v1", runs: [] } } : undefined,
    );
    vi.stubGlobal("fetch", m.fn);
    window.location.hash = "#/benchmark";
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Benchmark" })).toBeTruthy();
    expect(await screen.findByText("No real-world results yet")).toBeTruthy();
    expect(screen.getByText(/smoke-test runs are listed here for people who are/)).toBeTruthy();
    expect(m.calls.some((c) => c.url.pathname.startsWith("/api/v1/"))).toBe(false);
  });
});

describe("usage and spend", () => {
  const day = (date: string, costUsd: number, reviews = 0) => ({ date, costUsd, calls: reviews * 2, reviews });
  const SPEND = {
    currency: "USD",
    scope: "all",
    days: 7,
    windowStartUtc: "2026-11-09",
    generatedAtUtc: "2026-11-15T04:00:00Z",
    today: { spent: 1.9, cap: 2, remaining: 0.1 },
    month: { spent: 3.2, cap: 15, remaining: 11.8 },
    caps: { perReviewUsd: 0.5, perReviewTokens: 250000, perInstallationDayUsd: 1 },
    reviews: { count: 3, totalUsd: 0.045, avgUsd: 0.015, medianUsd: 0.012, maxUsd: 0.021 },
    daily: [
      day("2026-11-09", 0),
      day("2026-11-10", 0),
      day("2026-11-11", 0.02, 1),
      day("2026-11-12", 0),
      day("2026-11-13", 0),
      day("2026-11-14", 0),
      day("2026-11-15", 0.025, 2),
    ],
    byRepository: [
      { repositoryId: 1, fullName: "acme/api", reviews: 3, fixes: 1, calls: 6, tokens: 9000, costUsd: 0.06, avgReviewUsd: 0.015 },
    ],
    byRoleModel: [{ role: "security", model: "anthropic/claude-sonnet-5-5", calls: 3, tokens: 6000, costUsd: 0.03 }],
    unattributedUsd: 0.004,
  };

  it("shows caps, per-day, per-repository and per-agent spend, and switches the window", async () => {
    const m = signedIn((url) => {
      if (url.pathname === "/api/v1/stats/spend") return { body: { ...SPEND, days: Number(url.searchParams.get("days")) } };
      return undefined;
    });
    window.location.hash = "#/usage";
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Usage and spend" })).toBeTruthy();
    expect(await screen.findByText("acme/api")).toBeTruthy();
    const today = screen.getByRole("progressbar", { name: /Today \(UTC\)/ });
    expect(today.getAttribute("aria-valuenow")).toBe("95");
    expect(screen.getByText(/95% of the \$2\.00 cap/)).toBeTruthy();
    expect(screen.getByText("Security agent")).toBeTruthy();
    expect(screen.getByText(/\$0\.0040 in this window is not tied to a repository/)).toBeTruthy();
    expect(screen.getByRole("img", { name: /Daily spend over 7 days/ })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "90 days" }));
    await waitFor(() =>
      expect(m.calls.some((c) => c.url.pathname === "/api/v1/stats/spend" && c.url.searchParams.get("days") === "90")).toBe(true),
    );
    expect(screen.getByRole("button", { name: "90 days" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("explains a key limited to some repositories, and the empty state", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/spend")
        return {
          body: {
            ...SPEND,
            scope: "repositories",
            today: { spent: 0, cap: null, remaining: null },
            month: { spent: 0, cap: null, remaining: null },
            reviews: { count: 0, totalUsd: 0, avgUsd: null, medianUsd: null, maxUsd: null },
            daily: SPEND.daily.map((d) => ({ ...d, costUsd: 0, calls: 0, reviews: 0 })),
            byRepository: [],
            byRoleModel: [],
            unattributedUsd: null,
          },
        };
      return undefined;
    });
    window.location.hash = "#/usage";
    render(<App />);
    expect(await screen.findByText("Showing your repositories only")).toBeTruthy();
    expect(screen.getByText("No model spend in the last 7 days")).toBeTruthy();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("shows the error with its request id", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/spend")
        return { status: 503, body: { error: { code: "SERVICE_UNAVAILABLE", message: "DB down", requestId: "req_77" } } };
      return undefined;
    });
    window.location.hash = "#/usage";
    render(<App />);
    expect(await screen.findByText("DB down")).toBeTruthy();
    expect(screen.getByText("req_77")).toBeTruthy();
  });

  it("does not call a window empty when only unattributed spend exists", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/spend")
        return {
          body: {
            ...SPEND,
            daily: SPEND.daily.map((d) => ({ ...d, costUsd: 0, calls: 0, reviews: 0 })),
            byRepository: [],
            byRoleModel: [],
            unattributedUsd: 0.25,
          },
        };
      return undefined;
    });
    window.location.hash = "#/usage";
    render(<App />);
    expect(await screen.findByText(/\$0\.2500 in this window is not tied to a repository/)).toBeTruthy();
    expect(screen.queryByText(/No model spend/)).toBeNull();
  });

  it("marks the old numbers as updating while another window loads", async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((r) => (release = r));
    setToken("ido_abcdefghij_secretsecretsecret");
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://localhost");
      if (url.pathname === "/api/v1/me") return new Response(JSON.stringify(ME), { status: 200 });
      if (url.searchParams.get("days") === "90") await gate;
      return new Response(JSON.stringify({ ...SPEND, days: Number(url.searchParams.get("days")) }), { status: 200 });
    });
    window.location.hash = "#/usage";
    render(<App />);
    expect(await screen.findByText("acme/api")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "90 days" }));
    expect(await screen.findByText("Updating to the last 90 days…")).toBeTruthy();
    release?.();
    await waitFor(() => expect(screen.queryByText("Updating to the last 90 days…")).toBeNull());
  });
});

describe("acceptance", () => {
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
    windowStartUtc: "2026-10-17",
    generatedAtUtc: "2026-11-15T04:00:00Z",
    totals: counts({ accepted: 2, fixed: 4, dismissed: 1, rejected: 1, ignored: 2, open: 3 }),
    byRepository: [
      { repositoryId: 1, fullName: "acme/api", ...counts({ accepted: 2, fixed: 4, dismissed: 1, rejected: 1, ignored: 2, open: 3 }) },
    ],
    byCategory: [{ category: "security", ...counts({ accepted: 2, fixed: 4, open: 1 }) }],
    bySeverity: [{ severity: "high", ...counts({ accepted: 2, fixed: 4 }) }],
    byAgent: [
      { agent: "security", ...counts({ accepted: 2, fixed: 3 }) },
      { agent: "semgrep", ...counts({ fixed: 1, rejected: 1 }) },
    ],
    recent: [
      {
        findingKey: "F-ABC12",
        title: "SQL built from user input",
        category: "security",
        severity: "high",
        repository: "acme/api",
        pullRequestNumber: 12,
        outcome: "rejected",
        reason: "the input is an enum, not user text",
        decidedBy: "user:alice",
        atUtc: "2026-11-14T10:00:00Z",
      },
      {
        findingKey: "F-DEF34",
        title: "Retry loop runs one extra time",
        category: "correctness",
        severity: "medium",
        repository: "acme/api",
        pullRequestNumber: 13,
        outcome: "fixed",
        reason: "flagged lines changed by 1a2b3c4d5e6f",
        decidedBy: "ido",
        atUtc: "2026-11-13T10:00:00Z",
      },
    ],
  };

  it("shows the rate, the breakdowns and the latest outcomes with reasons, and switches the window", async () => {
    const m = signedIn((url) => {
      if (url.pathname === "/api/v1/stats/acceptance") return { body: { ...ACC, days: Number(url.searchParams.get("days")) } };
      return undefined;
    });
    window.location.hash = "#/acceptance";
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Acceptance" })).toBeTruthy();
    expect(await screen.findByText("acme/api")).toBeTruthy();
    expect(screen.getAllByText("60%")).toHaveLength(2); // the headline and acme/api: (2 + 4) / 10
    expect(screen.getByText("6 of 10 decided findings")).toBeTruthy();
    expect(screen.getByText("Semgrep")).toBeTruthy();
    expect(screen.getByText("Security agent")).toBeTruthy();
    expect(screen.getByText(/the input is an enum, not user text/)).toBeTruthy();
    expect(screen.getByText("(user:alice)")).toBeTruthy();
    expect(screen.getByText("(observed by Ido)")).toBeTruthy();
    expect(screen.getByRole("img", { name: /All posted findings: 2 accepted, 4 fixed/ })).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Acceptance", current: "page" }).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: "90 days" }));
    await waitFor(() =>
      expect(
        m.calls.some((c) => c.url.pathname === "/api/v1/stats/acceptance" && c.url.searchParams.get("days") === "90"),
      ).toBe(true),
    );
    expect(screen.getByRole("button", { name: "90 days" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("shows n/a while nothing is decided", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/acceptance")
        return { body: { ...ACC, totals: counts({ open: 2 }), byRepository: [], byCategory: [], bySeverity: [], byAgent: [], recent: [] } };
      return undefined;
    });
    window.location.hash = "#/acceptance";
    render(<App />);
    expect((await screen.findAllByText("n/a")).length).toBeGreaterThan(0); // acceptance and dismissal rates
    expect(screen.getByText("Nothing decided yet")).toBeTruthy();
  });

  it("explains a repository-limited key and the empty state", async () => {
    signedIn((url) => {
      if (url.pathname === "/api/v1/stats/acceptance")
        return {
          body: { ...ACC, scope: "repositories", totals: counts(), byRepository: [], byCategory: [], bySeverity: [], byAgent: [], recent: [] },
        };
      return undefined;
    });
    window.location.hash = "#/acceptance";
    render(<App />);
    expect(await screen.findByText("Showing your repositories only")).toBeTruthy();
    expect(screen.getByText("No findings posted in the last 30 days")).toBeTruthy();
  });

  it("shows a loading state, then the error with its request id", async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((r) => (release = r));
    setToken("ido_abcdefghij_secretsecretsecret");
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://localhost");
      if (url.pathname === "/api/v1/me") return new Response(JSON.stringify(ME), { status: 200 });
      await gate;
      return new Response(
        JSON.stringify({ error: { code: "SERVICE_UNAVAILABLE", message: "DB down", requestId: "req_88" } }),
        { status: 503 },
      );
    });
    window.location.hash = "#/acceptance";
    render(<App />);
    expect(await screen.findByText("Loading acceptance…")).toBeTruthy();
    release?.();
    expect(await screen.findByText("DB down")).toBeTruthy();
    expect(screen.getByText("req_88")).toBeTruthy();
  });
});
