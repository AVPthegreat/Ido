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
      if (url.pathname === "/api/v1/metrics/summary") return { body: SUMMARY };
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
      if (url.pathname === "/api/v1/metrics/summary")
        return { status: 503, body: { error: { code: "SERVICE_UNAVAILABLE", message: "DB down", requestId: "req_42" } } };
      if (url.pathname === "/api/v1/repositories")
        return { body: { data: [], pagination: { page: 1, perPage: 20, total: 0, totalPages: 1 } } };
      return undefined;
    });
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
    expect(within(card).getByText(/confirmed/)).toBeTruthy();
    const tool = screen.getByRole("article", { name: /Hardcoded key found by Semgrep/ });
    expect(within(tool).getByText(/Static tool: semgrep/)).toBeTruthy();
    expect(within(tool).getByText(/rule python.secrets/)).toBeTruthy();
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
      if (url.pathname === "/api/v1/metrics/benchmark")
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
