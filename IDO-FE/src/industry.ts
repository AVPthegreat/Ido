// Industry comparison data (components/Industry.tsx). Every competitor number carries its source:
//   m = measured by us (Ido's own runs: docs/report/real_world.md, docs/report/head_to_head.md)
//   p = published by the vendor (a fact on its own page: price, plan, hosting)
//   v = vendor claim (the vendor's own quality number, not checked by us)
//   t = third-party (someone else's benchmark or survey)
// No number is estimated. A missing number is null ("not published") or { na } ("not measured").
// Vendor pages read 13 Nov 2026 (eval/results/real_v2/matrix.json) and re-checked 2 Dec 2026
// (research notes with every quote: ted-jobs logs/ido-industry-metrics.md, outside this repo).

export type Source = "m" | "p" | "v" | "t";
export type Cell = { text: string; src?: Source; url?: string; date?: string; na?: boolean };
type Cells = {
  caught: Cell | null;
  right: Cell | null;
  falseAlarms: Cell | null;
  claim: Cell | null;
  speed: Cell | null;
  price: Cell | null;
  adoption: Cell | null;
  hosting: Cell | null;
};
export type ToolRow = { tool: string; ido?: boolean; cells: Cells };

const REAL = "https://github.com/AVPthegreat/Ido/blob/main/docs/report/real_world.md";
const H2H = "https://github.com/AVPthegreat/Ido/blob/main/docs/report/head_to_head.md";
const README = "https://github.com/AVPthegreat/Ido/blob/main/README.md";
const notMeasured: Cell = { text: "not measured", na: true };
const NOV13 = "read 13 Nov 2026";
const DEC2 = "read 2 Dec 2026";

export const INDUSTRY: ToolRow[] = [
  {
    tool: "Ido",
    ido: true,
    cells: {
      caught: { text: "70–73% (87 real PRs)", src: "m", url: REAL },
      right: { text: "83–90%", src: "m", url: REAL },
      falseAlarms: { text: "4–15%", src: "m", url: REAL },
      claim: { text: "100% of comments on the right lines", src: "m", url: REAL },
      speed: { text: "first comment in 30 s (median, live on GitHub)", src: "m", url: H2H },
      price: { text: "no list price yet; model cost $0.001–$0.013 per review", src: "m", url: REAL },
      adoption: { text: "pre-launch", na: true },
      hosting: { text: "self-hosted, any model provider; a human resolves every finding, Ido never approves", src: "p", url: README },
    },
  },
  {
    tool: "Qodo PR-Agent",
    cells: {
      caught: { text: "93% (same 87 PRs, open-source PR-Agent)", src: "m", url: REAL },
      right: { text: "51%", src: "m", url: REAL },
      falseAlarms: { text: "70%", src: "m", url: REAL },
      claim: { text: "Qodo: F1 60.1% on its own 100-PR benchmark", src: "v", url: "https://www.qodo.ai/blog/how-we-built-a-real-world-benchmark-for-ai-code-review/", date: "4 Feb 2026" },
      speed: { text: "9.0 s per review (median, our harness)", src: "m", url: REAL },
      price: { text: "PR-Agent free (MIT) + your model; hosted Qodo about $1.55 per review", src: "p", url: "https://www.qodo.ai/pricing/", date: DEC2 },
      adoption: { text: "PR-Agent: 16.8k GitHub stars", src: "p", url: "https://github.com/qodo-ai/pr-agent", date: DEC2 },
      hosting: { text: "PR-Agent self-hosted; optional auto-approve", src: "p", url: "https://github.com/qodo-ai/pr-agent", date: NOV13 },
    },
  },
  {
    tool: "CodeRabbit",
    cells: {
      caught: { text: "67% (11 PRs, free plan; Ido 89% on the same 11)", src: "m", url: H2H },
      right: { text: "86% (Ido 100% on the same 11)", src: "m", url: H2H },
      falseAlarms: { text: "1 of 2 clean PRs (Ido 0 of 2)", src: "m", url: H2H },
      claim: { text: "36.4% of its review comments accepted by developers (independent study, 10,191 PRs)", src: "t", url: "https://arxiv.org/abs/2607.03316", date: "Jul 2026" },
      speed: { text: "first comment in 145 s (median, its 11 PRs)", src: "m", url: H2H },
      price: { text: "$24–$72 per dev-month annual, $30–$90 monthly; free for public repos", src: "p", url: "https://www.coderabbit.ai/pricing", date: DEC2 },
      adoption: { text: "20,000+ customers; 3M+ PRs a week", src: "p", url: "https://coderabbit.ai/blog/coderabbit-100-million-arr", date: "12 Nov 2026" },
      hosting: { text: "SaaS, SOC 2; self-host on Enterprise; optional auto-approve", src: "p", url: "https://www.coderabbit.ai/trust-center", date: NOV13 },
    },
  },
  {
    tool: "GitHub Copilot code review",
    cells: {
      caught: notMeasured,
      right: notMeasured,
      falseAlarms: notMeasured,
      claim: { text: "actionable feedback in 71% of reviews, about 5.1 comments per review", src: "v", url: "https://blog.github.com/ai-and-ml/github-copilot/60-million-copilot-code-reviews-and-counting/", date: "5 Mar 2026" },
      speed: null,
      price: { text: "in paid Copilot plans (Pro $10, Pro+ $39 per user-month); reviews use AI credits ($0.01 each)", src: "p", url: "https://github.com/features/copilot/plans", date: DEC2 },
      adoption: { text: "60M reviews; more than 1 in 5 reviews on GitHub", src: "p", url: "https://blog.github.com/ai-and-ml/github-copilot/60-million-copilot-code-reviews-and-counting/", date: "5 Mar 2026" },
      hosting: { text: "GitHub-hosted; no self-hosting", src: "p", url: "https://github.com/features/copilot/copilot-business", date: NOV13 },
    },
  },
  {
    tool: "Cursor Bugbot",
    cells: {
      caught: null,
      right: null,
      falseAlarms: null,
      claim: { text: "\"70%+ of flags get resolved before merge\"", src: "v", url: "https://cursor.com/bugbot", date: DEC2 },
      speed: null,
      price: { text: "usage-based, about $1.00–$1.50 per review", src: "p", url: "https://cursor.com/bugbot", date: DEC2 },
      adoption: { text: "2M+ PRs a month", src: "p", url: "https://cursor.com/blog/building-bugbot", date: "15 Jan 2026" },
      hosting: { text: "SaaS, zero data retention with model providers; optional blocking check", src: "p", url: "https://cursor.com/security", date: NOV13 },
    },
  },
  {
    tool: "Greptile",
    cells: {
      caught: null,
      right: null,
      falseAlarms: null,
      claim: { text: "66% of its comments addressed (up from 52%)", src: "v", url: "https://www.greptile.com/blog/greptile-v5", date: "5 Aug 2026" },
      speed: { text: "median review time \"2:25\" (units not stated)", src: "v", url: "https://www.greptile.com/blog/greptile-v5", date: "5 Aug 2026" },
      price: { text: "$1 per review credit, no seat fee; 50 free credits a month", src: "p", url: "https://www.greptile.com/pricing", date: DEC2 },
      adoption: { text: "22,000+ teams", src: "p", url: "https://www.greptile.com/", date: DEC2 },
      hosting: { text: "SaaS, SOC 2; self-host on Enterprise", src: "p", url: "https://www.greptile.com/security", date: NOV13 },
    },
  },
  {
    tool: "Graphite",
    cells: {
      caught: null,
      right: null,
      falseAlarms: null,
      claim: { text: "\"less than 5%\" negative comment rate", src: "v", url: "https://graphite.com/features/agent", date: DEC2 },
      speed: null,
      price: { text: "$20–$40 per user-month (annual); limited free tier", src: "p", url: "https://graphite.com/pricing", date: DEC2 },
      adoption: null,
      hosting: { text: "SaaS, SOC 2; GitHub only", src: "p", url: "https://graphite.com/docs/ai-privacy-and-security", date: NOV13 },
    },
  },
  {
    tool: "Gemini Code Assist",
    cells: {
      caught: notMeasured,
      right: notMeasured,
      falseAlarms: notMeasured,
      claim: null,
      speed: null,
      price: { text: "not published (enterprise reviewer in Preview); at least 100 PR reviews a day per install", src: "p", url: "https://docs.cloud.google.com/gemini/docs/quotas", date: DEC2 },
      adoption: null,
      hosting: { text: "Google Cloud; no self-hosting", src: "p", url: "https://docs.cloud.google.com/gemini/docs/code-review/review-repo-code", date: NOV13 },
    },
  },
];

export const INDUSTRY_NOTES: string[] = [
  "Measured by us: 87 real pull requests from 52 open-source projects (60 with a known bug, 27 clean), 13 Nov 2026. Ido and PR-Agent ran on the same model (Claude Sonnet 5.5); Ido's range covers the single agent (Sonnet and Haiku) and the multi-agent default.",
  "CodeRabbit was measured live on GitHub on 13–14 Nov 2026 on its free plan, which reviewed only 11 of the 87 pull requests (about one review per hour). That is a small sample: read it as \"at least as good\", not as a final score. Copilot (no quota left) and Gemini (no review posted) could not be measured.",
  "On a larger set of 407 real pull requests in 7 languages (13–14 Nov 2026): Ido single agent on Sonnet caught 80% of bugs, 78% of comments were right, 10% of clean PRs flagged; PR-Agent 98%, 44% and 75%.",
  "Vendor quality claims use different definitions (resolved, addressed, accepted, negative): they are not comparable with each other or with our scores. No vendor publishes a false-alarm rate on clean pull requests.",
  "Prices and plans change often; each shows the day we read it.",
];

export type ThirdParty = { text: string; src: Source; source: string; url: string; date?: string };

export const THIRD_PARTY: ThirdParty[] = [
  {
    text: "ReviewBench (run by GitHub, itself a vendor; 219 PRs, 19 languages): F1 Copilot Max 75.7%, Qodo 68.3%, Cursor 60.9%, Greptile 33.4%. Precision is 95–97% for all four; recall decides the order. CodeRabbit, Graphite and Gemini are not listed.",
    src: "t",
    source: "review-bench.ai",
    url: "https://review-bench.ai/",
    date: "read 2 Dec 2026",
  },
  {
    text: "Martian Code Review Bench (50 PRs, LLM judge), as reported by Greptile: Greptile F1 65.1%, CodeRabbit 60.8%.",
    src: "t",
    source: "greptile.com (reporting Martian)",
    url: "https://www.greptile.com/content-library/greptile-martian-code-review-benchmark",
    date: "as of 1 Dec 2026",
  },
  {
    text: "Greptile's own benchmark (50 real bugs, run by Greptile): bugs caught Greptile 82%, Bugbot 58%, Copilot 52%, CodeRabbit 44%, Graphite 6%. False positives were not counted.",
    src: "v",
    source: "greptile.com/benchmarks",
    url: "https://www.greptile.com/benchmarks",
    date: "Jul 2025",
  },
  {
    text: "Cursor's comparison (run by Cursor, LLM-judged, public repos): share of flags resolved, Bugbot 78.1%, Greptile 63.5%, CodeRabbit 49.0%, Copilot 46.7%, Gemini Code Assist 30.9%.",
    src: "v",
    source: "cursor.com blog",
    url: "https://cursor.com/blog/bugbot-learning",
    date: "8 Apr 2026",
  },
  {
    text: "Independent study of CodeRabbit in the wild (31,073 comments, 239 repositories): 36.4% accepted, 56.3% rejected by developers.",
    src: "t",
    source: "arXiv 2607.03316",
    url: "https://arxiv.org/abs/2607.03316",
    date: "3 Jul 2026",
  },
  {
    text: "Human reviewers exchange 11.8% more rounds when reviewing AI-generated code (278,790 review conversations, 300 projects).",
    src: "t",
    source: "arXiv 2603.15911",
    url: "https://arxiv.org/abs/2603.15911",
    date: "Mar 2026",
  },
  {
    text: "Stack Overflow Developer Survey 2025: 84% use or plan to use AI tools; 46% distrust AI accuracy; 32.8% use AI for committing and reviewing code.",
    src: "t",
    source: "survey.stackoverflow.co",
    url: "https://survey.stackoverflow.co/2025/ai",
    date: "2025",
  },
];
