import { describe, expect, it, vi, afterEach } from "vitest";
import { render, screen, within } from "@testing-library/react";
import App from "../App";
import { Landing } from "../pages/Landing";
import { mockFetch } from "./fixtures";

afterEach(() => vi.unstubAllGlobals());

// The founder's rule: the navbar goes to pages; in-page sections are only in the "Jump to" row.
const PAGES: [string, string][] = [
  ["Benchmark", "/dashboard#/benchmark"],
  ["How it works", "/dashboard#/how-it-works"],
  ["Configuration", "/dashboard#/configuration"],
  ["Concepts", "/dashboard#/concepts"],
  ["Open dashboard", "/dashboard"],
];

function expectPageNav(nav: HTMLElement) {
  const links = within(nav).getAllByRole("link");
  // the logo, then the three pages, then Open dashboard; no in-page anchors
  expect(links.map((a) => a.getAttribute("href"))).toEqual(["/", ...PAGES.map(([, h]) => h)]);
  for (const [name, h] of PAGES) expect(within(nav).getByRole("link", { name: new RegExp(name) }).getAttribute("href")).toBe(h);
  for (const a of links) expect(a.getAttribute("href")?.startsWith("#")).toBe(false);
}

describe("site navbar", () => {
  it("links the landing page to the public pages, never to in-page anchors", () => {
    render(<Landing />);
    expectPageNav(screen.getByRole("navigation", { name: "Main" }));
    // in-page sections are in their own small row, and every target exists on the page
    const jump = screen.getByRole("navigation", { name: "On this page" });
    for (const a of within(jump).getAllByRole("link")) {
      const href = a.getAttribute("href")!;
      expect(href.startsWith("#")).toBe(true);
      expect(document.getElementById(href.slice(1))).not.toBeNull();
    }
  });

  it("shows the same navbar on a public page, with the current page marked", async () => {
    vi.stubGlobal("fetch", mockFetch(() => undefined).fn);
    window.location.hash = "#/concepts";
    render(<App />);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expectPageNav(nav);
    expect(within(nav).getByRole("link", { name: "Concepts" }).getAttribute("aria-current")).toBe("page");
    expect(within(nav).getByRole("link", { name: "Benchmark" }).getAttribute("aria-current")).toBeNull();
  });

  it("explains the numbers and compares tools on the landing page", () => {
    render(<Landing />);
    expect(screen.getByRole("heading", { name: "In plain words." })).toBeTruthy();
    for (const term of ["Recall", "Precision", "F1", "False alarms on clean PRs", "Grounding", "P50 latency", "Cost per PR", "Single agent", "Multi-agent", "PR-Agent", "Static analysis"])
      expect(screen.getByText(term, { selector: "dt b" })).toBeTruthy();
    const table = screen.getAllByRole("table")[0];
    // the features table follows the comparison table
    expect(screen.getByRole("region", { name: "Features table" })).toBeTruthy();
    expect(screen.getByRole("list", { name: "Cost per 1,000 reviews" })).toBeTruthy();
    for (const tool of ["Ido", "Qodo PR-Agent (open source)", "Qodo Merge (hosted)", "CodeRabbit", "GitHub Copilot code review", "Cursor Bugbot", "Greptile", "Graphite", "Gemini Code Assist"])
      expect(within(table).getByRole("rowheader", { name: new RegExp(`^${tool.replace(/[()]/g, "\\$&")}`) })).toBeTruthy();
    // the overall score is the first column after the tool name
    const heads = within(table).getAllByRole("columnheader").map((h) => h.textContent);
    expect(heads.slice(0, 2)).toEqual(["Tool", "Overall score (F1)"]);
    expect(heads[heads.length - 1]).toBe("Source");
    // Ido 0.77 vs PR-Agent 0.66; PR-Agent's high catch rate reads as "flags almost everything"
    const ido = within(table).getByRole("rowheader", { name: /^Ido/ }).closest("tr") as HTMLElement;
    expect(within(ido).getAllByRole("cell")[0].textContent).toMatch(/^77/);
    const pra = within(table).getByRole("rowheader", { name: /^Qodo PR-Agent/ }).closest("tr") as HTMLElement;
    expect(pra.textContent).toMatch(/flags almost everything/);
    expect(within(pra).getAllByRole("cell")[0].textContent).toMatch(/^66%/);
    // plain numbers, one source link per row; no "measured by us" badge, no "not published" filler
    expect(table.textContent).not.toMatch(/Measured by us|not published|not measured/);
    const cg = within(table).getByRole("rowheader", { name: /^Gemini/ }).closest("tr") as HTMLElement;
    expect(within(cg).getAllByRole("link")[0].getAttribute("href")).toMatch(/withmartian/);
    expect(within(cg).getAllByRole("link")[0].textContent).toMatch(/^Martian/);
  });
});
