import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import App from "../App";
import { getToken, githubStartHref, setToken } from "../api";
import { readOAuthCode } from "../session";
import { ME, mockFetch, REPO, SUMMARY } from "./fixtures";

afterEach(() => vi.unstubAllGlobals());

const PAGE = { data: [REPO], pagination: { page: 1, perPage: 20, total: 1, totalPages: 1 } };
const GITHUB_ON = { apiKey: true, github: true, githubStartUrl: "/api/v1/auth/github/start" };

function dashboardData(url: URL) {
  if (url.pathname === "/api/v1/me") return { body: ME };
  if (url.pathname === "/api/v1/stats/summary") return { body: SUMMARY };
  if (url.pathname === "/api/v1/repositories") return { body: PAGE };
  return undefined;
}

describe("readOAuthCode", () => {
  it("reads only the /oauth fragment", () => {
    expect(readOAuthCode("#/oauth?code=abc123")).toBe("abc123");
    expect(readOAuthCode("#/signin?code=abc123")).toBeNull();
    expect(readOAuthCode("#/oauth")).toBeNull();
    expect(readOAuthCode("#/oauth?code=" + "x".repeat(300))).toBeNull();
  });
});

describe("githubStartHref", () => {
  it("accepts only a path on the Ido API", () => {
    expect(githubStartHref(GITHUB_ON)).toBe("/api/v1/auth/github/start");
    expect(githubStartHref({ ...GITHUB_ON, githubStartUrl: "https://evil.example/x" })).toBeNull();
    expect(githubStartHref({ ...GITHUB_ON, github: false })).toBeNull();
  });
});

describe("Sign in with GitHub", () => {
  it("is hidden when the server has it off (or is older and answers 404)", async () => {
    const m = mockFetch(() => undefined);
    vi.stubGlobal("fetch", m.fn);
    render(<App />);
    await waitFor(() => expect(m.calls.some((c) => c.url.pathname === "/api/v1/auth/methods")).toBe(true));
    expect(screen.queryByRole("link", { name: /Sign in with GitHub/ })).toBeNull();
    expect(screen.getByLabelText("API key")).toBeTruthy();
  });

  it("shows the button next to the API-key form when on", async () => {
    const m = mockFetch((url) => (url.pathname === "/api/v1/auth/methods" ? { body: GITHUB_ON } : undefined));
    vi.stubGlobal("fetch", m.fn);
    render(<App />);
    const link = await screen.findByRole("link", { name: /Sign in with GitHub/ });
    expect(link.getAttribute("href")).toBe("/api/v1/auth/github/start");
    expect(screen.getByLabelText("API key")).toBeTruthy();
  });

  it("explains a refusal from the callback", async () => {
    window.location.hash = "#/signin?oauth_error=not_allowed";
    vi.stubGlobal("fetch", mockFetch(() => undefined).fn);
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toContain("Ask your Ido administrator");
  });

  it("trades the one-time code for a session and lands on the dashboard", async () => {
    window.location.hash = "#/oauth?code=one-time-code-123";
    const m = mockFetch((url, init) => {
      if (url.pathname === "/api/v1/auth/github/exchange") {
        expect(init.method).toBe("POST");
        expect(JSON.parse(String(init.body))).toEqual({ code: "one-time-code-123" });
        expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
        return { body: { token: "ido_sessionabc_secretsecretsecretsecret", expiresAt: "2026-11-15T18:00:00Z", login: ME.login, role: ME.role } };
      }
      return dashboardData(url);
    });
    vi.stubGlobal("fetch", m.fn);
    render(<App />);
    expect(await screen.findByRole("link", { name: "ido-demo/payments-api" })).toBeTruthy();
    expect(getToken()).toBe("ido_sessionabc_secretsecretsecretsecret");
    expect(window.location.hash).not.toContain("one-time-code-123");
  });

  it("shows an error when the code was already used", async () => {
    window.location.hash = "#/oauth?code=used-code-12345";
    const m = mockFetch((url) =>
      url.pathname === "/api/v1/auth/github/exchange"
        ? { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "expired", requestId: "r" } } }
        : undefined,
    );
    vi.stubGlobal("fetch", m.fn);
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toContain("expired or was already used");
    expect(getToken()).toBeNull();
  });

  it("sign-out asks the server to end the session", async () => {
    setToken("ido_sessionabc_secretsecretsecretsecret");
    const m = mockFetch((url) =>
      url.pathname === "/api/v1/auth/sign-out" ? { body: { revoked: true } } : dashboardData(url),
    );
    vi.stubGlobal("fetch", m.fn);
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /Sign out/ }));
    await waitFor(() => expect(m.calls.some((c) => c.url.pathname === "/api/v1/auth/sign-out")).toBe(true));
    const call = m.calls.find((c) => c.url.pathname === "/api/v1/auth/sign-out")!;
    expect((call.init.headers as Record<string, string>).Authorization).toBe(
      "Bearer ido_sessionabc_secretsecretsecretsecret",
    );
    expect(getToken()).toBeNull();
  });
});
