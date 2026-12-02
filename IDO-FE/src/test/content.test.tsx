import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "../App";
import { setToken } from "../api";
import { ROWS } from "../benchmarkData";
import { EXAMPLE_YML, REPO_OPTIONS, TEACHING_OPTIONS } from "../pages/Configuration";
import { ME, mockFetch } from "./fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  setToken(null);
  window.location.hash = "";
});

function publicVisit(hash: string) {
  const m = mockFetch(() => undefined);
  vi.stubGlobal("fetch", m.fn);
  window.location.hash = hash;
  render(<App />);
  return m;
}

describe("configuration page", () => {
  it("lists every .ido.yml option with its default, and the example file", async () => {
    publicVisit("#/configuration");
    expect(await screen.findByRole("heading", { level: 1, name: "Configuration" })).toBeTruthy();
    // every key the parser reads (src/ido/repo_config.py, src/ido/teaching/config.py)
    for (const key of [
      "enabled",
      "include",
      "exclude",
      "severity_threshold",
      "max_inline_comments",
      "skip_categories",
      "incremental",
      "rereview_max_per_hour",
      "rereview_max_usd_per_pr",
      "repo_context",
      "chunked_review",
      "max_review_chunks",
      "mode",
      "level",
      "reveal_fix_after",
      "instructors",
      "concepts_link_base",
      "batch",
      "batches",
    ])
      expect(screen.getByRole("rowheader", { name: key })).toBeTruthy();
    expect(REPO_OPTIONS.length + TEACHING_OPTIONS.length).toBe(19);

    const limit = screen.getByRole("rowheader", { name: "rereview_max_usd_per_pr" }).closest("tr") as HTMLElement;
    expect(within(limit).getByText(/may only tighten the server limit/)).toBeTruthy();

    // the example is shown in full and every top-level key in it is a real option
    expect(screen.getByLabelText("Example .ido.yml").textContent).toBe(EXAMPLE_YML);
    const known = new Set([...REPO_OPTIONS, ...TEACHING_OPTIONS].map((o) => o.key));
    for (const line of EXAMPLE_YML.split("\n")) {
      const m = /^#?\s?([a-z_]+):/.exec(line);
      if (m) expect(known.has(m[1])).toBe(true);
    }

    // where the file goes, what a bad file does, and the server caps
    const where = screen.getByRole("heading", { name: "Where it goes" }).parentElement as HTMLElement;
    expect(within(where).getByText("default branch")).toBeTruthy();
    expect(screen.getByText("repo_config_issues")).toBeTruthy();
    expect(screen.getByRole("rowheader", { name: "IDO_MAX_USD_PER_DAY" })).toBeTruthy();
    expect(screen.getByRole("rowheader", { name: "IDO_STATIC_ONLY" })).toBeTruthy();
  });

  it("copies the example with the Copy button", async () => {
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    publicVisit("#/configuration");
    fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(EXAMPLE_YML));
    expect(await screen.findByText("Copied")).toBeTruthy();
  });
});

describe("benchmark comparison", () => {
  it("shows real measured numbers, and 'not measured' for tools we could not measure", async () => {
    const m = mockFetch((url) =>
      url.pathname === "/api/eval/real/summary" ? { body: { dataset: "real_v1", runs: [] } } : undefined,
    );
    vi.stubGlobal("fetch", m.fn);
    window.location.hash = "#/benchmark";
    render(<App />);
    const table = await screen.findByRole("table", { name: /Measured accuracy and cost/ });

    // real_v2, eval/results/real_v2/summary.json: PR-Agent F1 0.6059, 74.5% false alarms, $0.01284
    const v2 = within(table).getByRole("rowgroup", { name: /real_v2: 407 real pull requests/ });
    const pra = within(v2).getByRole("rowheader", { name: /PR-Agent/ }).closest("tr") as HTMLElement;
    expect(within(pra).getByText(/60\.6%/)).toBeTruthy();
    expect(within(pra).getByText(/74\.5%/)).toBeTruthy();
    expect(within(pra).getByText("$0.0128")).toBeTruthy();
    expect(within(pra).getByText("eval/results/real_v2/summary.json")).toBeTruthy();
    const multi = within(v2).getByRole("rowheader", { name: /Ido multi-agent \(default model routing\)/ }).closest("tr") as HTMLElement;
    expect(within(multi).getAllByText(/79\.3%/).length).toBe(3); // precision, recall and F1 are all 0.7934

    // head to head: CodeRabbit measured on 11 PRs; Copilot and Gemini not measured
    const h2h = within(table).getByRole("rowgroup", { name: /Head to head on GitHub/ });
    const cr = within(h2h).getByRole("rowheader", { name: /^CodeRabbit/ }).closest("tr") as HTMLElement;
    expect(within(cr).getByText("11")).toBeTruthy();
    expect(within(cr).getByText(/75\.0%/)).toBeTruthy();
    for (const tool of [/GitHub Copilot/, /Gemini Code Assist/]) {
      const row = within(h2h).getByRole("rowheader", { name: tool }).closest("tr") as HTMLElement;
      expect(within(row).getByText("not measured")).toBeTruthy();
      expect(within(row).queryByText(/%/)).toBeNull();
    }

    // synthetic vs real is labelled
    expect(within(table).getAllByText("Synthetic").length).toBe(1);
    expect(within(table).getAllByText("Real PRs").length).toBe(4);
  });

  it("never invents a number for an unmeasured row", () => {
    for (const r of ROWS.filter((x) => !x.measured))
      expect([r.precision, r.recall, r.f1, r.fpr, r.cost, r.cases]).toEqual([null, null, null, null, null, null]);
  });
});

describe("teaching explainer", () => {
  it("explains teaching mode when no repository uses it yet", async () => {
    setToken("ido_abcdefghij_secretsecretsecret");
    const m = mockFetch((url) => {
      if (url.pathname === "/api/v1/me") return { body: ME };
      if (url.pathname === "/api/v1/teaching/overview")
        return {
          body: {
            scope: "all",
            days: 90,
            windowStartUtc: "2026-08-18",
            midpointUtc: "2026-10-01",
            generatedAtUtc: "2026-11-15T04:00:00Z",
            repositories: [],
            options: { installations: [], repositories: [], batches: [] },
            students: [],
            concepts: [],
          },
        };
      return undefined;
    });
    vi.stubGlobal("fetch", m.fn);
    window.location.hash = "#/teaching";
    render(<App />);
    const explainer = await screen.findByRole("region", { name: "What teaching mode is" });
    expect(within(explainer).getByText("How to switch it on")).toBeTruthy();
    expect(within(explainer).getByLabelText("Example teaching configuration").textContent).toMatch(/mode: teaching/);
    // the tutor comment uses the real glossary concept and never gives the fix
    expect(within(explainer).getByText(/User input pasted into a SQL string/)).toBeTruthy();
    expect(within(explainer).getByRole("link", { name: "Learn more" }).getAttribute("href")).toBe(
      "#/concepts/sql-injection",
    );
    expect(within(explainer).getByText(/it does not write the fix/)).toBeTruthy();
    expect(within(explainer).getByText("The 30 / 90 / 365 days buttons")).toBeTruthy();
    expect(screen.getByText("No repository is in teaching mode yet")).toBeTruthy();
  });
});

describe("how Ido works", () => {
  it("renders the steps, the limits and the links onward", async () => {
    publicVisit("#/how-it-works");
    await screen.findByRole("heading", { level: 1, name: "How Ido works" });
    for (const [i, step] of [
      "A pull request is opened",
      "Static tools scan the change",
      "AI specialists review it",
      "Every finding must show its evidence",
      "One review on the pull request",
      "People decide",
    ].entries()) {
      const heading = screen.getByRole("heading", { name: step });
      expect(within(heading.closest("li") as HTMLElement).getByText(`Step ${i + 1}`)).toBeTruthy();
    }
    expect(screen.getByText(/Does not run your code or your tests/)).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Configuration" }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: "Benchmark" }).length).toBeGreaterThan(0);
  });
});
