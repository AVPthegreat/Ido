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
export type ToolRow = { tool: string; ido?: boolean; note?: string; cells: Cells };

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
    cells: {
      f1: { text: "0.77 (multi-agent) · 0.79 (single, Sonnet)", ...IDO_SRC },
      caught: { text: "70–73%", ...IDO_SRC },
      right: { text: "83–90%", ...IDO_SRC },
      falseAlarms: { text: "4–15% of clean PRs flagged", ...IDO_SRC },
      price: { text: "$0.001–$0.013 per review (model cost; no list price yet)", ...IDO_SRC },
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
    note: "flags almost everything: 70% of clean PRs get a comment",
    cells: {
      f1: { text: "0.66", ...IDO_SRC },
      caught: { text: "93%", ...IDO_SRC },
      right: { text: "51%", ...IDO_SRC },
      falseAlarms: { text: "70% of clean PRs flagged", ...IDO_SRC },
      price: { text: "free (MIT) + your model: $0.0122 per review on Sonnet", ...IDO_SRC },
      other: null,
      hosting: { text: "self-hosted; optional auto-approve", origin: "p", src: "github.com/qodo-ai", url: "https://github.com/qodo-ai/pr-agent", date: NOV13 },
    },
  },
  {
    tool: "Qodo Merge (hosted)",
    cells: {
      f1: { text: "58.5%", ...M },
      caught: { text: "62.0%", ...M },
      right: { text: "55.4%", ...M },
      falseAlarms: { text: "79 unmatched comments on 50 PRs", ...M },
      price: { text: "about $1.55 per review; $30 a month for 2,000 credits", origin: "p", src: "qodo.ai", url: "https://www.qodo.ai/pricing/", date: DEC2 },
      other: { text: "F1 68.3% (precision 95.3%, recall 53.3%) on ReviewBench; Qodo Extended F1 65.8% on Martian", origin: "b", src: "ReviewBench (GitHub)", url: REVIEWBENCH, date: "28 Sep 2026" },
      hosting: { text: "hosted by Qodo; Enterprise plan on request", origin: "p", src: "qodo.ai", url: "https://www.qodo.ai/pricing/", date: DEC2 },
    },
  },
  {
    tool: "CodeRabbit",
    cells: {
      f1: { text: "42.2%", ...M },
      caught: { text: "59.5%", ...M },
      right: { text: "32.6%", ...M },
      falseAlarms: { text: "194 unmatched comments on 50 PRs", ...M },
      price: { text: "$24–$72 per dev-month annual, $30–$90 monthly; free for public repos", origin: "p", src: "coderabbit.ai", url: "https://www.coderabbit.ai/pricing", date: DEC2 },
      other: { text: "36.4% of its review comments accepted, 56.3% rejected by developers (10,191 PRs)", origin: "i", src: "arXiv 2607.03316", url: "https://arxiv.org/abs/2607.03316", date: "Jul 2026" },
      hosting: { text: "SaaS, SOC 2; self-host on Enterprise; optional auto-approve", origin: "p", src: "coderabbit.ai", url: "https://www.coderabbit.ai/trust-center", date: NOV13 },
    },
  },
  {
    tool: "GitHub Copilot code review",
    cells: {
      f1: { text: "48.7%", ...M },
      caught: { text: "66.5%", ...M },
      right: { text: "38.5%", ...M },
      falseAlarms: { text: "168 unmatched comments on 50 PRs", ...M },
      price: { text: "in Copilot Pro $10 and Pro+ $39 per user-month (not on Free); 1 AI credit = $0.01", origin: "p", src: "github.com", url: "https://github.com/features/copilot/plans", date: DEC2 },
      other: { text: "F1 75.7% (Max) / 72.7% (Balanced) on ReviewBench, GitHub's own benchmark", origin: "b", src: "ReviewBench (GitHub)", url: REVIEWBENCH, date: "16 Oct 2026" },
      hosting: { text: "GitHub-hosted; no self-hosting", origin: "p", src: "github.com", url: "https://github.com/features/copilot/copilot-business", date: NOV13 },
    },
  },
  {
    tool: "Cursor Bugbot",
    cells: {
      f1: { text: "51.4%", ...M },
      caught: { text: "46.8%", ...M },
      right: { text: "56.9%", ...M },
      falseAlarms: { text: "56 unmatched comments on 50 PRs", ...M },
      price: { text: "$1.00–$1.50 per review (average, usage-based)", origin: "p", src: "cursor.com", url: "https://cursor.com/bugbot", date: DEC2 },
      other: { text: "F1 60.9% (precision 96.0%, recall 44.5%) on ReviewBench", origin: "b", src: "ReviewBench (GitHub)", url: REVIEWBENCH, date: "27 Sep 2026" },
      hosting: { text: "SaaS, zero data retention with model providers; optional blocking check", origin: "p", src: "cursor.com", url: "https://cursor.com/security", date: NOV13 },
    },
  },
  {
    tool: "Greptile",
    cells: {
      f1: { text: "51.1% (v4)", ...M },
      caught: { text: "51.3%", ...M },
      right: { text: "50.9%", ...M },
      falseAlarms: { text: "78 unmatched comments on 50 PRs", ...M },
      price: { text: "$1 per credit (base review 1 credit), no seat fee; 50 free credits a month", origin: "p", src: "greptile.com", url: "https://www.greptile.com/pricing", date: DEC2 },
      other: { text: "82% of 50 bugs caught on its own benchmark (Bugbot 58%, Copilot 52%, CodeRabbit 44%, Graphite 6%)", origin: "b", src: "greptile.com", url: GREPTILE_BENCH, date: "Jul 2025" },
      hosting: { text: "SaaS, SOC 2; self-host on Enterprise", origin: "p", src: "greptile.com", url: "https://www.greptile.com/security", date: NOV13 },
    },
  },
  {
    tool: "Graphite",
    note: "comments rarely: right when it speaks, misses most bugs",
    cells: {
      f1: { text: "14.1%", ...M },
      caught: { text: "7.6%", ...M },
      right: { text: "100.0%", ...M },
      falseAlarms: { text: "0 unmatched comments on 50 PRs", ...M },
      price: { text: "$20–$40 per user-month, billed annually; free tier with limited AI reviews", origin: "p", src: "graphite.com", url: "https://graphite.com/pricing", date: DEC2 },
      other: { text: "\"Less than 5%\" negative comment rate", origin: "c", src: "graphite.com", url: "https://graphite.com/features/agent", date: DEC2 },
      hosting: { text: "SaaS, SOC 2; GitHub only", origin: "p", src: "graphite.com", url: "https://graphite.com/docs/ai-privacy-and-security", date: NOV13 },
    },
  },
  {
    tool: "Gemini Code Assist",
    cells: {
      f1: { text: "49.7%", ...M },
      caught: { text: "55.1%", ...M },
      right: { text: "45.3%", ...M },
      falseAlarms: { text: "105 unmatched comments on 50 PRs", ...M },
      price: { text: "free code reviews for public and private repos (consumer version)", origin: "p", src: "blog.google", url: "https://blog.google/technology/developers/gemini-code-assist-free/", date: "25 Feb 2025" },
      other: { text: "30.93% of its comments resolved (Cursor's comparison: Bugbot 78.13%, Copilot 46.69%)", origin: "b", src: "cursor.com", url: CURSOR_CMP, date: "8 Apr 2026" },
      hosting: { text: "Google Cloud; no self-hosting", origin: "p", src: "cloud.google.com", url: "https://docs.cloud.google.com/gemini/docs/code-review/review-repo-code", date: NOV13 },
    },
  },
];

/** The one-line caveat under every table. */
export const INDUSTRY_FOOTER =
  "Different test sets: Ido and PR-Agent were scored on Ido's 87 real PRs, the other tools on Martian's 50 PRs and the other benchmarks named in each chip, so numbers across rows are indicative.";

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
