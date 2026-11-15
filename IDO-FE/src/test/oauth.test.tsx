import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import App from "../App";
import { getToken, githubSignInUrl, githubStartHref, setToken } from "../api";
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
    expect(await screen.findByRole("button", { name: /Sign in with GitHub/ })).toBeTruthy();
    expect(screen.getByLabelText("API key")).toBeTruthy();
  });

  it("binds the sign-in to this tab: keeps a verifier, sends only its SHA-256", async () => {
    const url = await githubSignInUrl("/api/v1/auth/github/start");
    const verifier = sessionStorage.getItem("ido.oauthVerifier")!;
    expect(verifier).toMatch(/^[A-Za-z0-9_-]{43}$/);
    const binding = new URL(url, "http://x").searchParams.get("binding")!;
    expect(binding).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(url).not.toContain(verifier);
    expect(binding).toBe(await githubSignInUrlFor(verifier));
    // same S256 transform the API applies (RFC 7636 test vector)
    const vector = await githubSignInUrlFor("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk");
    expect(vector).toBe("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
  });

  it("explains a refusal from the callback", async () => {
    window.location.hash = "#/signin?oauth_error=not_allowed";
    vi.stubGlobal("fetch", mockFetch(() => undefined).fn);
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toContain("Ask your Ido administrator");
  });

  it("trades the one-time code for a session and lands on the dashboard", async () => {
    sessionStorage.setItem("ido.oauthVerifier", "tab-verifier-" + "v".repeat(40));
    window.location.hash = "#/oauth?code=one-time-code-123";
    const m = mockFetch((url, init) => {
      if (url.pathname === "/api/v1/auth/github/exchange") {
        expect(init.method).toBe("POST");
        expect(JSON.parse(String(init.body))).toEqual({
          code: "one-time-code-123",
          verifier: "tab-verifier-" + "v".repeat(40),
        });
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
    expect(sessionStorage.getItem("ido.oauthVerifier")).toBeNull(); // single use
  });

  it("refuses a code that was not started in this tab (login CSRF)", async () => {
    window.location.hash = "#/oauth?code=attacker-code-123";
    const m = mockFetch(() => undefined);
    vi.stubGlobal("fetch", m.fn);
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toContain("another tab or browser");
    expect(m.calls.some((c) => c.url.pathname === "/api/v1/auth/github/exchange")).toBe(false);
    expect(getToken()).toBeNull();
  });

  it("asks before replacing an existing session, and keeps it on No", async () => {
    setToken("ido_existingab_secretsecretsecretsecret");
    sessionStorage.setItem("ido.oauthVerifier", "tab-verifier-" + "v".repeat(40));
    window.location.hash = "#/oauth?code=one-time-code-123";
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    const m = mockFetch((url) => dashboardData(url));
    vi.stubGlobal("fetch", m.fn);
    render(<App />);
    expect(await screen.findByRole("link", { name: "ido-demo/payments-api" })).toBeTruthy();
    expect(confirm).toHaveBeenCalledOnce();
    expect(m.calls.some((c) => c.url.pathname === "/api/v1/auth/github/exchange")).toBe(false);
    expect(getToken()).toBe("ido_existingab_secretsecretsecretsecret");
  });

  it("shows an error when the code was already used", async () => {
    sessionStorage.setItem("ido.oauthVerifier", "tab-verifier-" + "v".repeat(40));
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

async function githubSignInUrlFor(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  let bin = "";
  for (const b of new Uint8Array(digest)) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
