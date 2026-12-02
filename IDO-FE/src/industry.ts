// Industry comparison data (components/Industry.tsx). Every number carries a source chip with its origin:
//   i = independent   (run by someone who does not sell the tool, e.g. Martian's benchmark, an academic study)
//   b = vendor benchmark (a benchmark run by a company that sells a reviewer: GitHub's ReviewBench, Greptile's,
//       Cursor's, and Ido's own report)
//   c = vendor claim  (a vendor's own number about its own product)
//   p = vendor page   (a fact on the vendor's own page: price, plan, hosting)
// No number is estimated: each figure is copied as written from the page in its url (read 2 Dec 2026).
// A cell with no public figure is null and shows an em dash.
//
// Main competitor source: Martian Code Review Bench, offline set (50 PRs, 5 open-source projects), the
// published dashboard data, default judge (Claude Opus 4.5) and default "core" profile:
// offline/analysis/benchmark_dashboard.json -> models.anthropic_claude-opus-4-5-20251101.overall_metrics.<tool>.core
// (file last changed 20 Aug 2026). Martian sells model routing, not a code reviewer.

export type Origin = "i" | "b" | "c" | "p";
export type Cell = { text: string; origin?: Origin; src?: string; url?: string; date?: string };
type Cells = {
  f1: Cell | null;
  caught: Cell | null;
  right: Cell | null;
  falseAlarms: Cell | null;
  price: Cell | null;
  other: Cell | null;
  hosting: Cell | null;
};
export type RowSource = { label: string; url: string };
export type ToolRow = { tool: string; ido?: boolean; note?: string; source: RowSource; cells: Cells };

const REPORT = "https://github.com/AVPthegreat/Ido/blob/main/docs/report/FINAL_REPORT.md#85-real-world-evaluation-measured-13-nov-2026";
const README = "https://github.com/AVPthegreat/Ido/blob/main/README.md";
const MARTIAN = "https://github.com/withmartian/code-review-benchmark/blob/main/offline/analysis/benchmark_dashboard.json";
const REVIEWBENCH = "https://review-bench.ai/";
const GREPTILE_BENCH = "https://www.greptile.com/benchmarks";
const GREPTILE_MARTIAN = "https://www.greptile.com/content-library/greptile-martian-code-review-benchmark";
const CURSOR_CMP = "https://cursor.com/blog/bugbot-learning";

const IDO_SRC = { origin: "b" as const, src: "Ido report, 87 PRs", url: REPORT, date: "13 Nov 2026" };
const M = { origin: "i" as const, src: "Martian, 50 PRs", url: MARTIAN, date: "Aug 2026" };
const DEC2 = "read 2 Dec 2026";
const NOV13 = "read 13 Nov 2026";

export const INDUSTRY: ToolRow[] = [
  {
    tool: "Ido",
    ido: true,
    source: { label: "Ido report, 87 PRs", url: REPORT },
    cells: {
      f1: { text: "77–79%", ...IDO_SRC },
      caught: { text: "70–73%", ...IDO_SRC },
      right: { text: "83–90%", ...IDO_SRC },
      falseAlarms: { text: "4–15% of clean PRs", ...IDO_SRC },
      price: { text: "$0.001–0.013 / review", ...IDO_SRC },
      other: {
        text: "407 real PRs, 7 languages: F1 0.79, 80% caught, 78% right, 10% of clean PRs flagged",
        origin: "b",
        src: "Ido report, 407 PRs",
        url: "https://github.com/AVPthegreat/Ido/blob/main/docs/report/real_world_v2.md",
        date: "14 Nov 2026",
      },
      hosting: { text: "self-hosted, any model provider; a human resolves every finding, Ido never approves", origin: "p", src: "README", url: README },
    },
  },
  {
    tool: "Qodo PR-Agent (open source)",
    source: { label: "Ido report, 87 PRs", url: REPORT },
    note: "flags almost everything",
    cells: {
      f1: { text: "66%", ...IDO_SRC },
      caught: { text: "93%", ...IDO_SRC },
      right: { text: "51%", ...IDO_SRC },
      falseAlarms: { text: "70% of clean PRs", ...IDO_SRC },
      price: { text: "Free + ~$0.012 / review", ...IDO_SRC },
      other: null,
      hosting: { text: "self-hosted; optional auto-approve", origin: "p", src: "github.com/qodo-ai", url: "https://github.com/qodo-ai/pr-agent", date: NOV13 },
    },
  },
  {
    tool: "Qodo Merge (hosted)",
    source: { label: "Martian, 50 PRs", url: MARTIAN },
    cells: {
      f1: { text: "58.5%", ...M },
      caught: { text: "62.0%", ...M },
      right: { text: "55% (98 of 177)", ...M },
      falseAlarms: { text: "79 extra comments", ...M },
      price: { text: "~$1.55 / review", origin: "p", src: "qodo.ai", url: "https://www.qodo.ai/pricing/", date: DEC2 },
      other: { text: "F1 68.3% (precision 95.3%, recall 53.3%) on ReviewBench; Qodo Extended F1 65.8% on Martian", origin: "b", src: "ReviewBench (GitHub)", url: REVIEWBENCH, date: "28 Sep 2026" },
      hosting: { text: "hosted by Qodo; Enterprise plan on request", origin: "p", src: "qodo.ai", url: "https://www.qodo.ai/pricing/", date: DEC2 },
    },
  },
  {
    tool: "CodeRabbit",
    source: { label: "Martian, 50 PRs", url: MARTIAN },
    cells: {
      f1: { text: "42.2%", ...M },
      caught: { text: "59.5%", ...M },
      right: { text: "33% (94 of 288)", ...M },
      falseAlarms: { text: "194 extra comments", ...M },
      price: { text: "$24–90 / dev / month", origin: "p", src: "coderabbit.ai", url: "https://www.coderabbit.ai/pricing", date: DEC2 },
      other: { text: "36.4% of its review comments accepted, 56.3% rejected by developers (10,191 PRs)", origin: "i", src: "arXiv 2607.03316", url: "https://arxiv.org/abs/2607.03316", date: "Jul 2026" },
      hosting: { text: "SaaS, SOC 2; self-host on Enterprise; optional auto-approve", origin: "p", src: "coderabbit.ai", url: "https://www.coderabbit.ai/trust-center", date: NOV13 },
    },
  },
  {
    tool: "GitHub Copilot code review",
    source: { label: "Martian, 50 PRs", url: MARTIAN },
    cells: {
      f1: { text: "48.7%", ...M },
      caught: { text: "66.5%", ...M },
      right: { text: "39% (105 of 273)", ...M },
      falseAlarms: { text: "168 extra comments", ...M },
      price: { text: "$10–39 / user / month", origin: "p", src: "github.com", url: "https://github.com/features/copilot/plans", date: DEC2 },
      other: { text: "F1 75.7% (Max) / 72.7% (Balanced) on ReviewBench, GitHub's own benchmark", origin: "b", src: "ReviewBench (GitHub)", url: REVIEWBENCH, date: "16 Oct 2026" },
      hosting: { text: "GitHub-hosted; no self-hosting", origin: "p", src: "github.com", url: "https://github.com/features/copilot/copilot-business", date: NOV13 },
    },
  },
  {
    tool: "Cursor Bugbot",
    source: { label: "Martian, 50 PRs", url: MARTIAN },
    cells: {
      f1: { text: "51.4%", ...M },
      caught: { text: "46.8%", ...M },
      right: { text: "57% (74 of 130)", ...M },
      falseAlarms: { text: "56 extra comments", ...M },
      price: { text: "$1–1.50 / review", origin: "p", src: "cursor.com", url: "https://cursor.com/bugbot", date: DEC2 },
      other: { text: "F1 60.9% (precision 96.0%, recall 44.5%) on ReviewBench", origin: "b", src: "ReviewBench (GitHub)", url: REVIEWBENCH, date: "27 Sep 2026" },
      hosting: { text: "SaaS, zero data retention with model providers; optional blocking check", origin: "p", src: "cursor.com", url: "https://cursor.com/security", date: NOV13 },
    },
  },
  {
    tool: "Greptile",
    source: { label: "Martian, 50 PRs", url: MARTIAN },
    cells: {
      f1: { text: "51.1%", ...M },
      caught: { text: "51.3%", ...M },
      right: { text: "51% (81 of 159)", ...M },
      falseAlarms: { text: "78 extra comments", ...M },
      price: { text: "$1 / review", origin: "p", src: "greptile.com", url: "https://www.greptile.com/pricing", date: DEC2 },
      other: { text: "82% of 50 bugs caught on its own benchmark (Bugbot 58%, Copilot 52%, CodeRabbit 44%, Graphite 6%)", origin: "b", src: "greptile.com", url: GREPTILE_BENCH, date: "Jul 2025" },
      hosting: { text: "SaaS, SOC 2; self-host on Enterprise", origin: "p", src: "greptile.com", url: "https://www.greptile.com/security", date: NOV13 },
    },
  },
  {
    tool: "Graphite",
    source: { label: "Martian, 50 PRs", url: MARTIAN },
    note: "posted only 12 comments; missed 146 of 158 bugs",
    cells: {
      f1: { text: "14.1%", ...M },
      caught: { text: "7.6%", ...M },
      right: { text: "100% (12 of 12)", ...M },
      falseAlarms: { text: "0 extra comments", ...M },
      price: { text: "$20–40 / user / month", origin: "p", src: "graphite.com", url: "https://graphite.com/pricing", date: DEC2 },
      other: { text: "\"Less than 5%\" negative comment rate", origin: "c", src: "graphite.com", url: "https://graphite.com/features/agent", date: DEC2 },
      hosting: { text: "SaaS, SOC 2; GitHub only", origin: "p", src: "graphite.com", url: "https://graphite.com/docs/ai-privacy-and-security", date: NOV13 },
    },
  },
  {
    tool: "Gemini Code Assist",
    source: { label: "Martian, 50 PRs", url: MARTIAN },
    cells: {
      f1: { text: "49.7%", ...M },
      caught: { text: "55.1%", ...M },
      right: { text: "45% (87 of 192)", ...M },
      falseAlarms: { text: "105 extra comments", ...M },
      price: { text: "Free (consumer)", origin: "p", src: "blog.google", url: "https://blog.google/technology/developers/gemini-code-assist-free/", date: "25 Feb 2025" },
      other: { text: "30.93% of its comments resolved (Cursor's comparison: Bugbot 78.13%, Copilot 46.69%)", origin: "b", src: "cursor.com", url: CURSOR_CMP, date: "8 Apr 2026" },
      hosting: { text: "Google Cloud; no self-hosting", origin: "p", src: "cloud.google.com", url: "https://docs.cloud.google.com/gemini/docs/code-review/review-repo-code", date: NOV13 },
    },
  },
];

/** The one-line caveat under every table. */
export const INDUSTRY_FOOTER =
  "Ido and PR-Agent: Ido's test of 87 real PRs. Other tools: Martian's independent benchmark of 50 PRs. Different test sets, so compare rows as indicative. \"Comments that were real bugs\" = of everything the tool posted, the share that pointed at a real bug (precision). \"Extra comments\" = comments matching no known bug.";

export const INDUSTRY_NOTES: string[] = [
  "Ido and PR-Agent: 87 real pull requests from 52 open-source projects (60 with a known bug, 27 clean), 13 Nov 2026, both on the same model (Claude Sonnet 5.5). Ido's range covers the single agent (Sonnet and Haiku) and the multi-agent default.",
  "Other tools: Martian Code Review Bench, offline set of 50 PRs from 5 open-source projects with known issues, judged by Claude Opus 4.5, default \"core\" profile. \"Unmatched comments\" are comments that match none of the known issues: Martian has no clean PRs, so it cannot count false alarms on clean PRs the way Ido's report does.",
  "Martian also publishes scores from two other judges (Sonnet 4.5, GPT-5.2); the table uses its default judge. See the source file.",
  "Prices and plans change often; each shows the day it was read.",
];

export type Benchmark = { text: string; origin: Origin; source: string; url: string; date?: string };

/** The benchmarks behind the table, so a reader can check the method of each. */
export const BENCHMARKS: Benchmark[] = [
  {
    text: "Martian Code Review Bench (offline): 50 PRs, 5 projects, LLM judge; covers Qodo, CodeRabbit, Copilot, Bugbot, Greptile, Graphite and Gemini. Martian does not sell a code reviewer.",
    origin: "i",
    source: "github.com/withmartian",
    url: "https://github.com/withmartian/code-review-benchmark",
    date: "Aug 2026",
  },
  {
    text: "ReviewBench (GitHub and Microsoft): 219 PRs, 187 repositories, 19 languages. F1: Copilot Max 75.7%, Qodo 68.3%, Cursor 60.9%, Greptile 33.4%; precision 95–97% for all four, recall decides the order. CodeRabbit, Graphite and Gemini are not listed.",
    origin: "b",
    source: "review-bench.ai",
    url: REVIEWBENCH,
    date: DEC2,
  },
  {
    text: "Martian online, last month, as reported by Greptile: F1 Greptile 65.1%, CodeRabbit 60.8%.",
    origin: "b",
    source: "greptile.com",
    url: GREPTILE_MARTIAN,
    date: "as of 1 Dec 2026",
  },
  {
    text: "Greptile's benchmark (50 real bugs, run by Greptile): caught Greptile 82%, Bugbot 58%, Copilot 52%, CodeRabbit 44%, Graphite 6%. False positives did not affect the score.",
    origin: "b",
    source: "greptile.com/benchmarks",
    url: GREPTILE_BENCH,
    date: "Jul 2025",
  },
  {
    text: "Cursor's comparison (run by Cursor, LLM judge, public repos): share of comments resolved by merge, Bugbot 78.13%, Greptile 63.49%, CodeRabbit 48.96%, Copilot 46.69%, Gemini Code Assist 30.93%.",
    origin: "b",
    source: "cursor.com blog",
    url: CURSOR_CMP,
    date: "8 Apr 2026",
  },
  {
    text: "Independent study of CodeRabbit in the wild (31,073 comments, 10,191 PRs, 239 repositories): 36.4% accepted, 7.3% discussed, 56.3% rejected.",
    origin: "i",
    source: "arXiv 2607.03316",
    url: "https://arxiv.org/abs/2607.03316",
    date: "Jul 2026",
  },
];
