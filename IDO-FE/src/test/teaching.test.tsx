import { describe, expect, it, vi, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "../App";
import { setToken } from "../api";
import { ME, mockFetch } from "./fixtures";
import type { Concept, TeachingOverview } from "../types";

afterEach(() => {
  vi.unstubAllGlobals();
  setToken(null);
  window.location.hash = "";
});

const SQLI: Concept = {
  id: "sql-injection",
  title: "SQL injection",
  category: "security",
  summary: "User input pasted into a SQL string can change what the query does.",
  explanation: "A database cannot tell which part of a SQL string you wrote.",
  question: "Where does each value in this query come from?",
  cwe: ["CWE-89"],
  example: { language: "python", risky: "cur.execute(q + name)", safer: "cur.execute(q, (name,))" },
};
const OBO: Concept = { ...SQLI, id: "off-by-one", title: "Off-by-one errors", category: "correctness", cwe: [] };

const half = (o: Partial<TeachingOverview["students"][0]["firstHalf"]> = {}) => ({
  posted: 2,
  pullRequests: 1,
  findingsPerPr: 2,
  decided: 2,
  actedRate: 0,
  ...o,
});

const OVERVIEW: TeachingOverview = {
  scope: "all",
  days: 90,
  windowStartUtc: "2026-08-18",
  midpointUtc: "2026-10-01",
  generatedAtUtc: "2026-11-15T04:00:00Z",
  repositories: [{ id: 1, fullName: "uni/cs101", installationId: 1, level: "beginner", batch: "cse-a" }],
  options: { installations: [{ id: 1, account: "uni" }], repositories: ["uni/cs101"], batches: ["cse-a", "cse-b"] },
  students: [
    {
      login: "alice",
      repositories: ["uni/cs101"],
      batches: ["cse-a"],
      pullRequests: 3,
      posted: 4,
      accepted: 1,
      fixed: 1,
      dismissed: 0,
      rejected: 0,
      ignored: 2,
      open: 0,
      decided: 4,
      actedRate: 0.5,
      concepts: [
        {
          concept: "sql-injection",
          title: "SQL injection",
          posted: 2,
          pullRequests: 2,
          repeat: true,
          accepted: 0,
          fixed: 0,
          dismissed: 0,
          rejected: 0,
          ignored: 2,
          open: 0,
        },
      ],
      repeatConcepts: ["sql-injection"],
      firstHalf: half(),
      secondHalf: half({ actedRate: 1 }),
      trend: "improving",
    },
  ],
  concepts: [
    { concept: "sql-injection", title: "SQL injection", posted: 2, students: 1, repeatStudents: 1, repeatLogins: ["alice"], repeatLoginsMore: 0 },
  ],
  topRepeats: [
    { concept: "sql-injection", title: "SQL injection", repeatStudents: 1, students: 1, posted: 2, logins: ["alice"], moreLogins: 0 },
  ],
  timeline: [
    { weekStartUtc: "2026-11-02", posted: 0, repeats: 0, pullRequests: 0, students: 0, topConcepts: [] },
    {
      weekStartUtc: "2026-11-09",
      posted: 3,
      repeats: 1,
      pullRequests: 2,
      students: 1,
      topConcepts: [{ concept: "sql-injection", title: "SQL injection", posted: 2 }],
    },
  ],
};

function signedIn(handler: Parameters<typeof mockFetch>[0]) {
  setToken("ido_abcdefghij_secretsecretsecret");
  const m = mockFetch((url, init) => {
    if (url.pathname === "/api/v1/me") return { body: ME };
    return handler(url, init);
  });
  vi.stubGlobal("fetch", m.fn);
  return m;
}

describe("concept glossary", () => {
  it("is public: the list and one concept render without a key", async () => {
    const m = mockFetch((url) => (url.pathname === "/api/v1/concepts" ? { body: { data: [SQLI, OBO] } } : undefined));
    vi.stubGlobal("fetch", m.fn);
    window.location.hash = "#/concepts";
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Concepts" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Security" })).toBeTruthy();
    expect(screen.getByRole("link", { name: /SQL injection/ }).getAttribute("href")).toBe("#/concepts/sql-injection");
    // the glossary request never carries an API key
    const call = m.calls.find((c) => c.url.pathname === "/api/v1/concepts");
    expect((call?.init.headers as Record<string, string>).Authorization).toBeUndefined();

    window.location.hash = "#/concepts/sql-injection";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
    expect(await screen.findByRole("heading", { name: "SQL injection" })).toBeTruthy();
    expect(screen.getByText("cur.execute(q, (name,))")).toBeTruthy();
    expect(screen.getByText("Where does each value in this query come from?")).toBeTruthy();
    expect(screen.getByText(/CWE-89/)).toBeTruthy();
  });

  it("says when a concept does not exist", async () => {
    const m = mockFetch((url) => (url.pathname === "/api/v1/concepts" ? { body: { data: [SQLI] } } : undefined));
    vi.stubGlobal("fetch", m.fn);
    window.location.hash = "#/concepts/nope";
    render(<App />);
    expect(await screen.findByText("Concept not found")).toBeTruthy();
  });
});

describe("faculty view", () => {
  it("lists students with repeat mistakes and trend, filters by batch, and exports CSV", async () => {
    const m = signedIn((url) => {
      if (url.pathname === "/api/v1/teaching/overview") return { body: OVERVIEW };
      if (url.pathname === "/api/v1/teaching/overview/export") return { body: "student,concept\n" };
      return undefined;
    });
    const create = vi.fn(() => "blob:x");
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() }));
    window.location.hash = "#/teaching";
    render(<App />);
    const alice = await screen.findByRole("button", { name: "alice" });
    expect(screen.getAllByText("Improving").length).toBe(2); // the tile label and the row
    expect(screen.getAllByRole("link", { name: /SQL injection/ })[0].getAttribute("href")).toBe(
      "#/concepts/sql-injection",
    );
    fireEvent.click(alice);
    expect(screen.getByRole("table", { name: "Concepts flagged for alice" })).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Batch"), { target: { value: "cse-b" } });
    await waitFor(() =>
      expect(
        m.calls.some(
          (c) => c.url.pathname === "/api/v1/teaching/overview" && c.url.searchParams.get("batch") === "cse-b",
        ),
      ).toBe(true),
    );

    fireEvent.click(screen.getByRole("button", { name: /Export CSV/ }));
    await waitFor(() => expect(create).toHaveBeenCalled());
    const exp = m.calls.find((c) => c.url.pathname === "/api/v1/teaching/overview/export");
    expect((exp?.init.headers as Record<string, string>).Authorization).toMatch(/^Bearer /);
    expect(exp?.url.searchParams.get("batch")).toBe("cse-b");
  });

  it("tells a student they see only their own pull requests, and explains an empty install", async () => {
    signedIn((url) =>
      url.pathname === "/api/v1/teaching/overview" ? { body: { ...OVERVIEW, scope: "self" } } : undefined,
    );
    window.location.hash = "#/teaching";
    const { unmount } = render(<App />);
    expect(await screen.findByText("Showing your own pull requests")).toBeTruthy();
    unmount();

    signedIn((url) =>
      url.pathname === "/api/v1/teaching/overview"
        ? {
            body: {
              ...OVERVIEW,
              students: [],
              repositories: [],
              concepts: [],
              options: { installations: [], repositories: [], batches: [] },
            },
          }
        : undefined,
    );
    render(<App />);
    expect(await screen.findByText("No repository is in teaching mode yet")).toBeTruthy();
  });

  it("shows top repeated mistakes, who repeats them, and findings over time", async () => {
    signedIn((url) => (url.pathname === "/api/v1/teaching/overview" ? { body: OVERVIEW } : undefined));
    window.location.hash = "#/teaching";
    render(<App />);
    const top = (await screen.findByRole("heading", { name: "Top repeated mistakes" })).closest("section") as HTMLElement;
    expect(screen.getByRole("heading", { name: "Class insights" })).toBeTruthy();
    expect(within(top).getByRole("link", { name: "SQL injection" }).getAttribute("href")).toBe("#/concepts/sql-injection");
    expect(within(top).getByText("alice")).toBeTruthy();
    expect(within(top).getByText(/1 of 1 student · 2 findings/)).toBeTruthy();
    // the weekly chart: a plain-English summary for screen readers, a legend and a table view
    expect(screen.getByRole("heading", { name: "Over time" })).toBeTruthy();
    expect(screen.getAllByLabelText(/3 findings over 2 weeks, 1 of them repeats/).length).toBeGreaterThan(0);
    expect(screen.getByText("Repeat (same concept as an earlier PR)")).toBeTruthy();
    expect(screen.getByText(/Most flagged in the week of 9 Nov: SQL injection/)).toBeTruthy();
    const concepts = screen.getByRole("heading", { name: "Per concept, across the class" }).closest("section") as HTMLElement;
    expect(within(concepts).getByText(/Repeated by/)).toBeTruthy();
  });

  it("shows +N more when the API capped a long login list", async () => {
    signedIn((url) =>
      url.pathname === "/api/v1/teaching/overview"
        ? {
            body: {
              ...OVERVIEW,
              topRepeats: [{ ...OVERVIEW.topRepeats[0], repeatStudents: 53, students: 60, logins: ["alice"], moreLogins: 52 }],
              concepts: [{ ...OVERVIEW.concepts[0], repeatStudents: 53, repeatLogins: ["alice"], repeatLoginsMore: 52 }],
            },
          }
        : undefined,
    );
    window.location.hash = "#/teaching";
    render(<App />);
    const top = (await screen.findByRole("heading", { name: "Top repeated mistakes" })).closest("section") as HTMLElement;
    expect(within(top).getByText(/\+52 more/)).toBeTruthy();
    const concepts = screen.getByRole("heading", { name: "Per concept, across the class" }).closest("section") as HTMLElement;
    expect(within(concepts).getByText(/\+52 more/)).toBeTruthy();
  });

  it("says plainly when nothing was repeated and when a week range is empty", async () => {
    signedIn((url) =>
      url.pathname === "/api/v1/teaching/overview"
        ? {
            body: {
              ...OVERVIEW,
              topRepeats: [],
              concepts: [{ ...OVERVIEW.concepts[0], repeatStudents: 0, repeatLogins: [] }],
              timeline: [OVERVIEW.timeline[0]],
            },
          }
        : undefined,
    );
    window.location.hash = "#/teaching";
    render(<App />);
    expect(await screen.findByText(/No repeated mistakes in this period/)).toBeTruthy();
    expect(screen.getAllByLabelText("No findings in the 1 week shown.").length).toBeGreaterThan(0);
    expect(screen.queryByText(/Repeated by/)).toBeNull();
  });

  it("a student sees their own progress and never classmates' logins", async () => {
    signedIn((url) =>
      url.pathname === "/api/v1/teaching/overview" ? { body: { ...OVERVIEW, scope: "self" } } : undefined,
    );
    window.location.hash = "#/teaching";
    const { unmount } = render(<App />);
    expect(await screen.findByRole("heading", { name: "Your repeated mistakes" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Your progress" })).toBeTruthy();
    expect(screen.queryByText(/Repeated by/)).toBeNull();
    unmount();

    signedIn((url) =>
      url.pathname === "/api/v1/teaching/overview"
        ? {
            body: {
              ...OVERVIEW,
              scope: "self",
              students: [],
              repositories: [],
              concepts: [],
              topRepeats: [],
              options: { installations: [], repositories: [], batches: [] },
            },
          }
        : undefined,
    );
    render(<App />);
    expect(await screen.findByText("None of your pull requests has been reviewed in teaching mode yet")).toBeTruthy();
  });

  it("shows the API error with a retry", async () => {
    signedIn((url) =>
      url.pathname === "/api/v1/teaching/overview"
        ? { status: 503, body: { error: { code: "SERVICE_UNAVAILABLE", message: "DB down", requestId: "req_9" } } }
        : undefined,
    );
    window.location.hash = "#/teaching";
    render(<App />);
    expect(await screen.findByText(/DB down/)).toBeTruthy();
  });
});
