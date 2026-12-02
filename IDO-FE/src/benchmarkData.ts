// Every measured benchmark number shown on the Benchmark page, copied from committed result
// files. Nothing here is estimated: a tool or a metric we did not measure is `null` and the page
// shows "not measured".
//
// To regenerate after a new run, read the `overall` block of each run from the files named in
// `source` (repository root), for example:
//   python3 -c "import json; [print(r['label'], r['overall']) for r in json.load(open('eval/results/real_v2/summary.json'))['runs']]"
//   python3 -c "import json; [print(k, v['overall']) for k, v in json.load(open('eval/results/bench/latest.json'))['configs'].items()]"
//   python3 -c "import json; d = json.load(open('eval/results/h2h/summary.json')); [print(k, v['all'], v['common']) for k, v in d['tools'].items()]"
//   python3 -c "import json; print(json.load(open('eval/results/improve/runs/heldout-single-sonnet-v3.json'))['configs'])"
// Keys used: precision, recall, f1, fpr_clean_prs, cost_usd_per_review, cases, errors.

export type DatasetKind = "real" | "synthetic";

export interface BenchDataset {
  id: string;
  kind: DatasetKind;
  title: string;
  /** One plain sentence: what the pull requests are and how many have a known bug. */
  about: string;
  measured: string;
}

export interface BenchRow {
  dataset: string;
  name: string;
  /** Ido, an outside tool, or a no-AI baseline. */
  who: "ido" | "external" | "baseline";
  help?: string;
  /** false: the tool was not measured on this dataset (every metric shows "not measured"). */
  measured: boolean;
  cases: number | null;
  errors?: number;
  precision: number | null;
  recall: number | null;
  f1: number | null;
  /** Share of clean pull requests (no known bug) that still got a comment. */
  fpr: number | null;
  /** How many clean pull requests the false-alarm rate is over, when it is very few. */
  fprOf?: number;
  cost: number | null;
  /** Shown instead of a number when the cost was not measured or was not a model cost. */
  costNote?: string;
  /** A repeat of the same setup scored differently: shown so nobody quotes one lucky run. */
  repeat?: string;
  note?: string;
  source: string;
}

export const DATASETS: BenchDataset[] = [
  {
    id: "real_v2",
    kind: "real",
    title: "real_v2: 407 real pull requests, 7 languages",
    about:
      "Real code from 224 open-source projects (Python, JavaScript, TypeScript, Go, Java, PHP, Ruby). 305 pull requests put back a real bug that the project later fixed; 102 are ordinary changes with no known bug. Bug lines were labelled by an AI agent, not a person.",
    measured: "13-14 Nov 2026",
  },
  {
    id: "real_v2_heldout",
    kind: "real",
    title: "real_v2 held-out part, after the Quality v2 changes (today's default settings)",
    about:
      "The 240 real_v2 pull requests (179 with a bug, 61 clean) that were never looked at while tuning Ido. Measured once with the new prompts and checks that are now the default.",
    measured: "14 Nov 2026",
  },
  {
    id: "h2h",
    kind: "real",
    title: "Head to head on GitHub: the 87 real_v1 pull requests, live",
    about:
      "The same 87 pull requests opened on a public GitHub repository, with every installed AI reviewer at default settings on its free plan. Only comments placed on a line were scored.",
    measured: "13-14 Nov 2026",
  },
  {
    id: "real_v1",
    kind: "real",
    title: "real_v1: 87 real pull requests (Python, JavaScript, TypeScript)",
    about:
      "Real code from 52 open-source projects. 60 pull requests put back a real security bug from a published advisory; 27 are ordinary changes with no known bug.",
    measured: "13 Nov 2026",
  },
  {
    id: "bench_v1",
    kind: "synthetic",
    title: "bench_v1: 45 hand-built cases (synthetic)",
    about:
      "Pull requests we wrote for the test: 37 planted bugs (security, logic, quality) and 9 clean cases. Because the bugs were written for the test, every score here is higher than on real code.",
    measured: "13 Nov 2026",
  },
];

const REAL_V2 = "eval/results/real_v2/summary.json";
const REAL_V1 = "eval/results/real/summary.json";
const H2H = "eval/results/h2h/summary.json (method: docs/report/head_to_head.md)";
const BENCH = "eval/results/bench/latest.json (run 20261113-181056)";

const notMeasured = (dataset: string, name: string, who: BenchRow["who"], note: string, source: string): BenchRow => ({
  dataset,
  name,
  who,
  measured: false,
  cases: null,
  precision: null,
  recall: null,
  f1: null,
  fpr: null,
  cost: null,
  note,
  source,
});

export const ROWS: BenchRow[] = [
  // real_v2, all 407 cases
  {
    dataset: "real_v2",
    name: "Ido multi-agent (default model routing)",
    who: "ido",
    help: "Triage, specialists, verifier and judge; security and verifier on Sonnet, the rest on Haiku.",
    measured: true,
    cases: 407,
    precision: 0.7934,
    recall: 0.7934,
    f1: 0.7934,
    fpr: 0.1275,
    cost: 0.01367,
    repeat: "A repeat run scored F1 75.0%.",
    source: REAL_V2,
  },
  {
    dataset: "real_v2",
    name: "Ido multi-agent, every agent on Haiku",
    who: "ido",
    measured: true,
    cases: 407,
    precision: 0.7951,
    recall: 0.7377,
    f1: 0.7653,
    fpr: 0.1373,
    cost: 0.00292,
    source: REAL_V2,
  },
  {
    dataset: "real_v2",
    name: "Ido single agent, Sonnet",
    who: "ido",
    help: "One reviewing agent, with the same evidence check and verifier.",
    measured: true,
    cases: 407,
    precision: 0.7814,
    recall: 0.7967,
    f1: 0.789,
    fpr: 0.098,
    cost: 0.01185,
    source: REAL_V2,
  },
  {
    dataset: "real_v2",
    name: "Ido single agent, Haiku",
    who: "ido",
    measured: true,
    cases: 407,
    precision: 0.7729,
    recall: 0.7475,
    f1: 0.76,
    fpr: 0.1471,
    cost: 0.00118,
    repeat: "A repeat run scored F1 74.7%.",
    source: REAL_V2,
  },
  {
    dataset: "real_v2",
    name: "Static tools only (Semgrep with Ido's rules, no AI)",
    who: "baseline",
    help: "Posted no comment at all on these pull requests, so precision cannot be computed.",
    measured: true,
    cases: 407,
    precision: null,
    recall: 0,
    f1: 0,
    fpr: 0,
    cost: 0,
    source: REAL_V2,
  },
  {
    dataset: "real_v2",
    name: "PR-Agent 0.49 (open source, on Sonnet)",
    who: "external",
    measured: true,
    cases: 407,
    errors: 4,
    precision: 0.4384,
    recall: 0.9803,
    f1: 0.6059,
    fpr: 0.7451,
    cost: 0.01284,
    source: REAL_V2,
  },

  // real_v2 held-out, Quality v2
  {
    dataset: "real_v2_heldout",
    name: "Ido single agent, Sonnet (Quality v2)",
    who: "ido",
    measured: true,
    cases: 240,
    precision: 0.8534,
    recall: 0.9106,
    f1: 0.8811,
    fpr: 0.1148,
    cost: 0.01501,
    note: "Same 240 pull requests before the changes: F1 78.0%.",
    source: "eval/results/improve/runs/heldout-single-sonnet-v3.json (eval/results/improve/results.md)",
  },
  {
    dataset: "real_v2_heldout",
    name: "Ido single agent, Haiku (Quality v2)",
    who: "ido",
    measured: true,
    cases: 240,
    precision: 0.7929,
    recall: 0.8771,
    f1: 0.8329,
    fpr: 0.1803,
    cost: 0.00153,
    source: "eval/results/improve/runs/heldout-single-haiku-v3.json",
  },
  {
    dataset: "real_v2_heldout",
    name: "Ido multi-agent v2, every agent on Haiku",
    who: "ido",
    measured: true,
    cases: 240,
    precision: 0.8103,
    recall: 0.8827,
    f1: 0.845,
    fpr: 0.1639,
    cost: 0.00419,
    source: "eval/results/improve/runs/heldout-multi-v2-haiku.json",
  },

  // head to head on GitHub
  {
    dataset: "h2h",
    name: "Ido, live on GitHub (all 87 pull requests)",
    who: "ido",
    help: "The deployed multi-agent pipeline; it reviewed all 87.",
    measured: true,
    cases: 87,
    precision: 0.8627,
    recall: 0.7333,
    f1: 0.7928,
    fpr: 0.1481,
    cost: null,
    costNote: "not measured (server spend not read)",
    source: H2H,
  },
  {
    dataset: "h2h",
    name: "Ido, on the 11 pull requests CodeRabbit also reviewed",
    who: "ido",
    measured: true,
    cases: 11,
    precision: 1,
    recall: 0.8889,
    f1: 0.9412,
    fpr: 0,
    fprOf: 2,
    cost: null,
    costNote: "not measured",
    note: "Only 9 bugs and 2 clean pull requests: treat as a small sample.",
    source: H2H,
  },
  {
    dataset: "h2h",
    name: "CodeRabbit (free plan, on the same 11)",
    who: "external",
    help: "The free plan allows about one review per hour, so it reviewed 11 of 87; the other 76 were rate limited.",
    measured: true,
    cases: 11,
    precision: 0.8571,
    recall: 0.6667,
    f1: 0.75,
    fpr: 0.5,
    fprOf: 2,
    cost: null,
    costNote: "free plan",
    source: H2H,
  },
  notMeasured(
    "h2h",
    "GitHub Copilot code review",
    "external",
    "Asked on all 87 pull requests; answered every time that it was unable to review (insufficient quota).",
    H2H,
  ),
  notMeasured(
    "h2h",
    "Gemini Code Assist",
    "external",
    "Made no comment, review or check on any pull request (most likely not installed on the repository).",
    "docs/report/head_to_head.md",
  ),

  // real_v1
  {
    dataset: "real_v1",
    name: "Ido multi-agent (default model routing)",
    who: "ido",
    measured: true,
    cases: 87,
    precision: 0.8571,
    recall: 0.7,
    f1: 0.7706,
    fpr: 0.1481,
    cost: 0.01317,
    source: REAL_V1,
  },
  {
    dataset: "real_v1",
    name: "Ido multi-agent, security agent on Haiku",
    who: "ido",
    measured: true,
    cases: 87,
    precision: 0.8298,
    recall: 0.65,
    f1: 0.729,
    fpr: 0.1852,
    cost: 0.00671,
    source: REAL_V1,
  },
  {
    dataset: "real_v1",
    name: "Ido multi-agent, every agent on Haiku",
    who: "ido",
    measured: true,
    cases: 87,
    precision: 0.8163,
    recall: 0.6667,
    f1: 0.734,
    fpr: 0.1111,
    cost: 0.00256,
    source: REAL_V1,
  },
  {
    dataset: "real_v1",
    name: "Ido single agent, Sonnet",
    who: "ido",
    measured: true,
    cases: 87,
    precision: 0.8462,
    recall: 0.7333,
    f1: 0.7857,
    fpr: 0.1111,
    cost: 0.01011,
    repeat: "A repeat run scored F1 76.4%.",
    source: REAL_V1,
  },
  {
    dataset: "real_v1",
    name: "Ido single agent, Haiku",
    who: "ido",
    measured: true,
    cases: 87,
    precision: 0.8302,
    recall: 0.7333,
    f1: 0.7787,
    fpr: 0.1111,
    cost: 0.00101,
    repeat: "A repeat run scored F1 80.7%.",
    source: REAL_V1,
  },
  {
    dataset: "real_v1",
    name: "Static tools only (Semgrep with Ido's rules, no AI)",
    who: "baseline",
    help: "Posted no comment at all, so precision cannot be computed.",
    measured: true,
    cases: 87,
    precision: null,
    recall: 0,
    f1: 0,
    fpr: 0,
    cost: 0,
    source: REAL_V1,
  },
  {
    dataset: "real_v1",
    name: "PR-Agent 0.49 (open source, on Sonnet)",
    who: "external",
    measured: true,
    cases: 87,
    errors: 3,
    precision: 0.5138,
    recall: 0.9333,
    f1: 0.6627,
    fpr: 0.7037,
    cost: 0.01222,
    source: REAL_V1,
  },

  // bench_v1 (synthetic)
  {
    dataset: "bench_v1",
    name: "Ido multi-agent (default model routing)",
    who: "ido",
    measured: true,
    cases: 45,
    precision: 0.9024,
    recall: 1,
    f1: 0.9487,
    fpr: 0,
    cost: 0.01101,
    source: BENCH,
  },
  {
    dataset: "bench_v1",
    name: "Ido single agent",
    who: "ido",
    measured: true,
    cases: 45,
    precision: 1,
    recall: 0.973,
    f1: 0.9863,
    fpr: 0,
    cost: 0.0087,
    source: BENCH,
  },
  {
    dataset: "bench_v1",
    name: "Static tools only (Semgrep with Ido's rules, no AI)",
    who: "baseline",
    measured: true,
    cases: 45,
    precision: 1,
    recall: 0.1892,
    f1: 0.3182,
    fpr: 0,
    cost: 0,
    source: BENCH,
  },
  notMeasured(
    "bench_v1",
    "PR-Agent",
    "external",
    "Not in the latest measured results for this dataset.",
    "eval/results/bench/latest.json",
  ),
];

/** real_v3 (216 larger pull requests) is built but no reviewer has been run on it yet. */
export const NOT_YET_RUN =
  "real_v3 (216 larger real pull requests, 3 to 12 files each) is built, but Ido has not been run on it yet, so it has no row. Plan: docs/report/real_world_v3_plan.md.";
