import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import App from "../App";
import { setToken } from "../api";
import { safeCheckoutUrl } from "../pages/Team";
import { ME, mockFetch } from "./fixtures";
import type { Team } from "../types";

afterEach(() => {
  vi.unstubAllGlobals();
  window.location.hash = "";
});

const PLANS = [
  { code: "free", name: "Free", reviewsPerMonth: 50, maxRepositories: 1, perSeat: false, priceInr: 0, priceUsd: 0 },
  { code: "team", name: "Team", reviewsPerMonth: 200, maxRepositories: null, perSeat: true, priceInr: 699, priceUsd: 15 },
];

function team(over: Partial<Team> = {}): Team {
  return {
    id: 7,
    name: "acme",
    role: "admin",
    status: "active",
    installationStatus: "active",
    checklist: { appInstalled: true, repositoriesSelected: true, firstReview: false, teammatesInvited: false, done: false },
    usage: {
      plan: PLANS[0],
      state: "free",
      seats: 1,
      reviewsUsed: 12,
      reviewLimit: 50,
      resetsAt: "2026-12-01T00:00:00Z",
      paused: false,
      banner: null,
      subscriptionStatus: null,
      subscriptionProvider: null,
      currentPeriodEnd: null,
      cancelAtPeriodEnd: false,
      duplicateSubscription: false,
      refundOwed: false,
      canResume: false,
    },
    members: [{ userId: 1, login: "meera", role: "admin" }],
    invites: [],
    repositories: [
      { id: 1, fullName: "acme/api", isActive: true, covered: true },
      { id: 2, fullName: "acme/web", isActive: true, covered: false },
    ],
    billing: {
      configured: true,
      live: false,
      providers: [
        { name: "razorpay", currency: "INR", state: "ok", live: false },
        { name: "stripe", currency: "USD", state: "not_configured", live: false },
      ],
      plans: PLANS,
    },
    ...over,
  };
}

function open(handler: Parameters<typeof mockFetch>[0]) {
  setToken("ido_abcdefghij_secretsecretsecret");
  const m = mockFetch((url, init) => (url.pathname === "/api/v1/me" ? { body: ME } : handler(url, init)));
  vi.stubGlobal("fetch", m.fn);
  window.location.hash = "#/team";
  render(<App />);
  return m;
}

describe("team page", () => {
  it("explains how to start when the person has no team", async () => {
    open((url) => (url.pathname === "/api/v1/teams" ? { body: { data: [], selfServe: true } } : undefined));
    expect(await screen.findByText("You are not in a team yet")).toBeTruthy();
    expect(screen.getByText(/Install the Ido GitHub App/)).toBeTruthy();
  });

  it("shows the checklist, usage and a test-mode checkout limited to configured providers", async () => {
    const m = open((url) => {
      if (url.pathname === "/api/v1/teams") return { body: { data: [{ id: 7, name: "acme", role: "admin", status: "active" }], selfServe: true } };
      if (url.pathname === "/api/v1/teams/7") return { body: team() };
      if (url.pathname === "/api/v1/teams/7/billing/checkout")
        return { body: { url: "https://evil.example/pay", provider: "razorpay", testMode: true } };
      return undefined;
    });
    expect(await screen.findByText("GitHub App installed")).toBeTruthy();
    expect(screen.getByText("12 / 50")).toBeTruthy();
    expect(screen.getByText(/Test mode/)).toBeTruthy();
    const usd = screen.getByRole("radio", { name: /USD/ }) as HTMLInputElement;
    expect(usd.disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /Upgrade/ }));
    // a checkout address outside the payment providers is never opened
    expect((await screen.findByRole("alert")).textContent).toContain("not recognised");
    const call = m.calls.find((c) => c.url.pathname.endsWith("/billing/checkout"));
    expect(JSON.parse(String(call?.init.body))).toEqual({ currency: "INR", seats: 1 });
  });

  it("shows the paused banner and 'billing not configured'", async () => {
    const paused = team({
      usage: { ...team().usage, paused: true, reviewsUsed: 50, banner: "Reviews are paused: this month's 50 reviews are used." },
      billing: { configured: false, live: false, providers: [], plans: PLANS },
    });
    open((url) => {
      if (url.pathname === "/api/v1/teams") return { body: { data: [{ id: 7, name: "acme", role: "admin", status: "active" }], selfServe: true } };
      if (url.pathname === "/api/v1/teams/7") return { body: paused };
      return undefined;
    });
    expect((await screen.findByRole("alert")).textContent).toContain("Reviews are paused");
    expect(screen.getByText("Billing is not configured")).toBeTruthy();
  });

  it("invites by GitHub username and shows the server's error in the page", async () => {
    const m = open((url) => {
      if (url.pathname === "/api/v1/teams") return { body: { data: [{ id: 7, name: "acme", role: "admin", status: "active" }], selfServe: true } };
      if (url.pathname === "/api/v1/teams/7") return { body: team() };
      if (url.pathname === "/api/v1/teams/7/invites")
        return { status: 422, body: { error: { code: "UNPROCESSABLE", message: "Could not invite ghost: GitHub has no account named 'ghost'.", requestId: "r" } } };
      return undefined;
    });
    fireEvent.change(await screen.findByLabelText(/GitHub username/), { target: { value: "@ghost" } });
    expect(screen.getByRole("option", { name: "Student" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Instructor" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Invite" }));
    expect((await screen.findByRole("alert")).textContent).toContain("no account named");
    const call = m.calls.find((c) => c.url.pathname.endsWith("/invites"));
    expect(JSON.parse(String(call?.init.body))).toEqual({ login: "ghost", role: "member" });
  });

  it("hides admin controls from a member", async () => {
    open((url) => {
      if (url.pathname === "/api/v1/teams") return { body: { data: [{ id: 7, name: "acme", role: "member", status: "active" }], selfServe: true } };
      if (url.pathname === "/api/v1/teams/7") return { body: team({ role: "member" }) };
      return undefined;
    });
    expect(await screen.findByText("Only a team admin can change the plan.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
    await waitFor(() => expect(screen.getByText("Not on the Free plan")).toBeTruthy());
  });
});

describe("team page after a reinstall", () => {
  it("offers to confirm former members and to resume an ending plan", async () => {
    const t = team({
      usage: {
        ...team().usage,
        plan: PLANS[1],
        state: "active",
        subscriptionStatus: "active",
        subscriptionProvider: "stripe",
        cancelAtPeriodEnd: true,
        canResume: true,
      },
      invites: [{ id: 9, login: "bob", role: "member", expiresAt: "2026-12-01T00:00:00Z", status: "to_confirm" }],
    });
    const m = open((url) => {
      if (url.pathname === "/api/v1/teams") return { body: { data: [{ id: 7, name: "acme", role: "admin", status: "active" }], selfServe: true } };
      if (url.pathname === "/api/v1/teams/7") return { body: t };
      if (url.pathname === "/api/v1/teams/7/invites/9/confirm") return { body: { ok: true } };
      if (url.pathname === "/api/v1/teams/7/billing/resume") return { body: { ok: true, message: "The plan will renew as before.", url: null } };
      return undefined;
    });
    fireEvent.click(await screen.findByRole("button", { name: "Confirm bob" }));
    expect(await screen.findByText("bob is back in the team.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Resume subscription" }));
    expect(await screen.findByText("The plan will renew as before.")).toBeTruthy();
    expect(m.calls.some((c) => c.url.pathname.endsWith("/billing/resume"))).toBe(true);
  });
});

describe("safeCheckoutUrl", () => {
  it("allows only https payment-provider hosts", () => {
    expect(safeCheckoutUrl("https://checkout.stripe.com/c/pay/cs_test_1")).toContain("checkout.stripe.com");
    expect(safeCheckoutUrl("https://rzp.io/i/abc")).toContain("rzp.io");
    expect(safeCheckoutUrl("http://checkout.stripe.com/x")).toBeNull();
    expect(safeCheckoutUrl("https://checkout.stripe.com.evil.example/x")).toBeNull();
    expect(safeCheckoutUrl("javascript:alert(1)")).toBeNull();
  });
});
