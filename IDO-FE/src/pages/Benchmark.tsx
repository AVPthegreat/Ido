import { useState, type ReactNode } from "react";
import { CheckCircle2, FlaskConical, Gauge, Target, XCircle } from "lucide-react";
import { api } from "../api";
import { IndustryFull } from "../components/Industry";
import { Empty, ErrorState, Loading, PageHeader, Pager, Stat, Term } from "../components/ui";
import { DATASETS, NOT_YET_RUN, ROWS, type BenchRow } from "../benchmarkData";
import { GLOSSARY } from "../glossary";
import { formatDate, href, pct, useAsync } from "../lib";
import { useSession } from "../session";
import type { BenchConfig, BenchmarkRun, RealRun } from "../types";

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

// The harness reports medians under these keys; lane `bench` may add the
// spec's FPR / line-grounding keys. F1 is derived only when both inputs exist.
export function headline(m: Record<string, unknown>) {
  const precision = num(m.precision);
  const recall = num(m.recall_localized) ?? num(m.recall);
  const f1 =
    num(m.f1) ??
    (precision !== null && recall !== null && precision + recall > 0 ? (2 * precision * recall) / (precision + recall) : null);
  return {
    precision,
    recall,
    f1,
    fpr: num(m.false_positive_rate) ?? num(m.fpr),
    grounding: num(m.line_grounding_accuracy) ?? num(m.line_grounding),
    latency: num(m.latency_ms),
    tokens: num(m.total_tokens),
    cost: num(m.cost_usd),
  };
}

/** The project's targets (BRD success metrics), shown next to every measured number. */
const TARGETS = { f1: 0.75, fpr: 0.15, grounding: 0.98 };

function Verdict({ value, target, lowerIsBetter = false }: { value: number | null; target?: number; lowerIsBetter?: boolean }) {
  if (value === null) return <span className="text-fg/80">n/a</span>;
  if (target === undefined) return <span className="tabular-nums">{pct(value, 1)}</span>;
  const ok = lowerIsBetter ? value <= target : value >= target;
  return (
    <span className={`inline-flex flex-wrap items-center gap-x-1.5 tabular-nums ${ok ? "text-ok" : "text-danger"}`}>
      {ok ? <CheckCircle2 aria-hidden size={13} /> : <XCircle aria-hidden size={13} />}
      {pct(value, 1)} <span className="text-[11px] opacity-90">{ok ? "meets target" : "below target"}</span>
    </span>
  );
}

const fmtLatency = (ms: number | null) => (ms !== null ? `${(ms / 1000).toFixed(2)} s` : "n/a");
const fmtCost = (usd: number | null) => (usd !== null ? `$${usd.toFixed(4)}` : "unknown");

function RunCard({ run, targets }: { run: BenchmarkRun; targets: Record<string, number> }) {
  const h = headline(run.metrics);
  return (
    <li className="card p-5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-fg">{run.dataset}</span>
        <span className="text-sm text-fg/80">{run.model || "unknown model"}</span>
        {run.simulated && (
          <span className="tag" title={GLOSSARY.simulated}>
            Simulated, not a model result
          </span>
        )}
        <span className="ml-auto text-xs text-fg/80">{formatDate(run.startedAt)}</span>
      </div>
      <dl className="mt-4 grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
        <div>
          <dt className="mb-1 text-xs text-fg/80">F1 (target ≥ {pct(targets.f1)})</dt>
          <dd>
            <Verdict value={h.f1} target={targets.f1} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-fg/80">Precision</dt>
          <dd>
            <Verdict value={h.precision} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-fg/80">Recall (±2 lines)</dt>
          <dd>
            <Verdict value={h.recall} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-fg/80">False-alarm rate (target ≤ {pct(targets.falsePositiveRate)})</dt>
          <dd>
            <Verdict value={h.fpr} target={targets.falsePositiveRate} lowerIsBetter />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-fg/80">Line grounding (target ≥ {pct(targets.lineGroundingAccuracy)})</dt>
          <dd>
            <Verdict value={h.grounding} target={targets.lineGroundingAccuracy} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-fg/80">Latency (median)</dt>
          <dd className="tabular-nums">{fmtLatency(h.latency)}</dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-fg/80">Tokens (median)</dt>
          <dd className="tabular-nums">{h.tokens !== null ? Math.round(h.tokens).toLocaleString() : "n/a"}</dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-fg/80">Cost per PR</dt>
          <dd className="tabular-nums">{h.cost !== null ? `$${h.cost.toFixed(4)}` : "n/a"}</dd>
        </div>
      </dl>
      <details className="mt-4 text-xs">
        <summary className="cursor-pointer text-fg/80 hover:text-fg">All metrics</summary>
        <pre className="code mt-1.5">{JSON.stringify(run.metrics, null, 2)}</pre>
        <p className="mt-1 text-fg/80">
          harness {run.harnessVersion} · config {run.configHash.slice(0, 12)} · {run.runsPerCase} run(s) per case
        </p>
      </details>
    </li>
  );
}

const CONFIG_LABELS: Record<string, string> = {
  static: "Static only (Semgrep/CodeQL)",
  signals: "Built-in regex signals",
  single: "Single reviewer agent",
  multi: "Multi-agent",
  "multi-mcp": "Multi-agent + MCP context",
  pragent: "PR-Agent baseline",
};

const CONFIG_HELP: Record<string, string> = {
  static: "No AI: only the static analysers.",
  signals: "No AI: Ido's own pattern checks.",
  single: "One reviewing agent, with the gate and verifier.",
  multi: "Triage, three specialists, gate, verifier and judge: Ido's full pipeline.",
  "multi-mcp": "The full pipeline with extra repository context.",
  pragent: "An open-source reviewer, run on the same cases for comparison.",
};

function Th({ children }: { children: ReactNode }) {
  return (
    <th scope="col" className="whitespace-nowrap px-4 py-3 text-[11px] font-medium uppercase tracking-[0.14em] text-fg/80">
      {children}
    </th>
  );
}

interface Row {
  key: string;
  name: string;
  help?: string;
  meta?: string;
  external?: boolean;
  o: Pick<
    BenchConfig["overall"],
    "cases" | "errors" | "precision" | "recall" | "f1" | "fpr_clean_prs" | "line_grounding" | "latency_ms_p50" | "cost_usd_per_review"
  >;
}

function BenchTable({ rows, caption }: { rows: Row[]; caption: string }) {
  return (
    <div className="card overflow-x-auto">
      <table className="w-full min-w-[1000px] text-left text-sm">
        <caption className="px-4 pt-4 text-left text-sm text-fg/80">{caption}</caption>
        <thead className="border-b border-fg/10">
          <tr>
            <Th>Configuration</Th>
            <Th>Cases</Th>
            <Th>
              <Term k="precision" below>
                Precision
              </Term>
            </Th>
            <Th>
              <Term k="recall" below>
                Recall
              </Term>
            </Th>
            <Th>
              <Term k="f1" below>
                F1
              </Term>{" "}
              (≥ 75%)
            </Th>
            <Th>
              <Term k="fpr" below>
                False alarms
              </Term>{" "}
              (≤ 15%)
            </Th>
            <Th>
              <Term k="grounding" below>
                Grounding
              </Term>{" "}
              (≥ 98%)
            </Th>
            <Th>
              <Term k="latency" below>
                p50 latency
              </Term>
            </Th>
            <Th>
              <Term k="cost" below>
                Cost / PR
              </Term>
            </Th>
          </tr>
        </thead>
        <tbody className="divide-y divide-fg/10">
          {rows.map(({ key, name, help, meta, external, o }) => (
            <tr key={key} className="align-top">
              <th scope="row" className="min-w-[15rem] px-4 py-3.5 font-medium text-fg">
                {name}
                {external && <span className="tag ml-2 align-middle">External baseline</span>}
                {help && <span className="block text-xs font-normal text-fg/80">{help}</span>}
                {meta && <span className="mt-0.5 block text-xs font-normal text-fg/80">{meta}</span>}
              </th>
              <td className="px-4 py-3.5 tabular-nums">
                {o.cases}
                {o.errors > 0 && <span className="block text-xs text-danger">{o.errors} error(s)</span>}
              </td>
              <td className="px-4 py-3.5">
                <Verdict value={o.precision} />
              </td>
              <td className="px-4 py-3.5">
                <Verdict value={o.recall} />
              </td>
              <td className="px-4 py-3.5">
                <Verdict value={o.f1} target={TARGETS.f1} />
              </td>
              <td className="px-4 py-3.5">
                <Verdict value={o.fpr_clean_prs} target={TARGETS.fpr} lowerIsBetter />
              </td>
              <td className="px-4 py-3.5">
                <Verdict value={o.line_grounding} target={TARGETS.grounding} />
              </td>
              <td className="px-4 py-3.5 tabular-nums">{fmtLatency(o.latency_ms_p50)}</td>
              <td className="px-4 py-3.5 tabular-nums">{fmtCost(o.cost_usd_per_review)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const REAL_LABELS: Record<string, string> = {
  static: "Static only (Semgrep, Ido rules)",
  "single Sonnet": "Single agent, Sonnet",
  "single Sonnet r2": "Single agent, Sonnet (run 2)",
  "single Haiku": "Single agent, Haiku",
  "single Haiku r2": "Single agent, Haiku (run 2)",
  multi: "Multi-agent (default routing)",
  "multi Haiku-security": "Multi-agent, security agent on Haiku",
  "multi all-Haiku": "Multi-agent, every agent on Haiku",
  "PR-Agent": "PR-Agent (Sonnet)",
};

export function realRows(runs: RealRun[]): Row[] {
  return runs.map((r) => ({
    key: r.label,
    name: REAL_LABELS[r.label] ?? r.label,
    help: r.what,
    external: r.config === "pragent",
    o: r.overall,
  }));
}

function RealWorldSection() {
  const res = useAsync(() => api.realSummary(), []);
  return (
    <section aria-labelledby="bench-real" className="mb-12">
      <p className="eyebrow mb-2">Real-world (87 real PRs)</p>
      <h2 id="bench-real" className="mb-1 text-xl font-medium text-fg">
        Real open-source pull requests (real_v1)
      </h2>
      <p className="mb-4 max-w-3xl text-sm leading-relaxed text-fg/80">
        87 real pull requests from 52 open-source projects (Python, JavaScript, TypeScript). 60 re-introduce a real bug
        taken from a published security-advisory fix; 27 are ordinary merged changes with no known bug, to count false
        alarms. PR-Agent, an open-source AI reviewer, ran on the same cases for comparison. This is the harder,
        more honest test.
      </p>
      {res.loading && !res.data ? (
        <Loading label="Loading the real-world results" />
      ) : res.error ? (
        <ErrorState error={res.error} onRetry={res.reload} />
      ) : !res.data || res.data.runs.length === 0 ? (
        <Empty title="No real-world results yet" icon={Gauge}>
          Results appear here once the real-world benchmark has been run and its summary published.
        </Empty>
      ) : (
        <BenchTable
          rows={realRows(res.data.runs)}
          caption="One row per measured run on all 87 pull requests. Runs marked run 2 repeat the same setup, to show how much results vary between runs."
        />
      )}
    </section>
  );
}

function BenchLatestSection() {
  const res = useAsync(() => api.benchLatest(), []);
  return (
    <section aria-labelledby="bench-latest" className="mb-12">
      <p className="eyebrow mb-2">Synthetic (45 cases)</p>
      <h2 id="bench-latest" className="mb-1 text-xl font-medium text-fg">
        Known-bug benchmark (bench_v1)
      </h2>
      <p className="mb-4 max-w-3xl text-sm leading-relaxed text-fg/80">
        45 hand-built pull requests with 37 planted, labelled bugs (security, logic and quality) and 9 clean ones. Every
        configuration reviews the same cases, so the rows show what each layer adds. Because the bugs were written for the
        test, scores here are higher than on real code.
      </p>
      {res.loading && !res.data ? (
        <Loading label="Loading the benchmark summary" />
      ) : res.error ? (
        <ErrorState error={res.error} onRetry={res.reload} />
      ) : !res.data || Object.keys(res.data.configs).length === 0 ? (
        <Empty title="No measured benchmark yet" icon={Gauge}>
          Results appear here after someone runs <code>ido eval run --config static,single,multi --llm real</code>. Only
          measured runs are shown, never the offline fake provider.
        </Empty>
      ) : (
        <>
          <BenchTable
            caption="Latest measured result per configuration on the labelled known-bug dataset (bench_v1)."
            rows={Object.entries(res.data.configs).map(([name, c]) => ({
              key: name,
              name: CONFIG_LABELS[name] ?? name,
              help: CONFIG_HELP[name],
              meta: `${c.model ?? "no LLM"} · ${c.split} · ${c.run_at}`,
              external: name === "pragent",
              o: c.overall,
            }))}
          />
          <p className="mt-2 text-xs text-fg/80">Updated {res.data.updated_at}. {res.data.note}</p>
        </>
      )}
    </section>
  );
}

/** One plain line per number in the comparison table. */
const METRICS: [string, string][] = [
  ["Precision", "Of the comments a tool posted, the share that pointed at the real bug. High means little noise."],
  ["Recall", "Of the known bugs, the share the tool commented on (within 2 lines). High means little is missed."],
  ["F1", "One score that balances precision and recall. 100% would be every bug found with no wrong comment."],
  [
    "False alarms on clean PRs",
    "Of the pull requests with no known bug, the share where the tool still commented. Lower is better.",
  ],
  ["Cost per review", "Average AI model cost of one review, in US dollars, at the provider's list price."],
  ["Cases", "How many pull requests the row was measured on. Real PRs are harder than hand-built ones."],
];

function MetricLegend() {
  return (
    <section aria-labelledby="legend" className="rise mb-10">
      <h2 id="legend" className="eyebrow mb-3">
        How to read the numbers
      </h2>
      <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {METRICS.map(([label, text]) => (
          <div key={label} className="card p-4">
            <dt className="text-sm font-medium text-fg">{label}</dt>
            <dd className="mt-1 text-sm leading-relaxed text-fg/80">{text}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-fg/80">
        <span className="inline-flex items-center gap-1.5">
          <Target aria-hidden size={15} /> Project targets:
        </span>
        <span>F1 at least 75%</span>
        <span>False alarms at most 15%</span>
        <span className="inline-flex items-center gap-1 text-ok">
          <CheckCircle2 aria-hidden size={14} /> meets target
        </span>
        <span className="inline-flex items-center gap-1 text-danger">
          <XCircle aria-hidden size={14} /> below target
        </span>
      </p>
    </section>
  );
}

const WHO_TAG: Record<BenchRow["who"], string | null> = {
  ido: null,
  external: "Other tool",
  baseline: "No AI",
};

function CompareRow({ r }: { r: BenchRow }) {
  const tag = WHO_TAG[r.who];
  return (
    <tr className="align-top">
      <th scope="row" className="min-w-[16rem] px-4 py-3 font-medium text-fg">
        {r.name}
        {tag && <span className="tag ml-2 align-middle text-[11px]">{tag}</span>}
        {r.help && <span className="block text-xs font-normal text-fg/80">{r.help}</span>}
        {r.repeat && <span className="mt-0.5 block text-xs font-normal text-fg/80">{r.repeat}</span>}
        {r.measured && r.note && <span className="mt-0.5 block text-xs font-normal text-fg/80">{r.note}</span>}
      </th>
      {r.measured ? (
        <>
          <td className="px-4 py-3 tabular-nums">
            {r.cases}
            {r.errors ? <span className="block text-xs text-danger">{r.errors} failed</span> : null}
          </td>
          <td className="px-4 py-3">
            <Verdict value={r.precision} />
          </td>
          <td className="px-4 py-3">
            <Verdict value={r.recall} />
          </td>
          <td className="px-4 py-3">
            <Verdict value={r.f1} target={TARGETS.f1} />
          </td>
          <td className="px-4 py-3">
            <Verdict value={r.fpr} target={TARGETS.fpr} lowerIsBetter />
            {r.fprOf !== undefined && <span className="block text-xs text-fg/80">of only {r.fprOf} clean PRs</span>}
          </td>
          <td className="px-4 py-3 tabular-nums">
            {r.cost !== null ? `$${r.cost.toFixed(4)}` : <span className="text-fg/80">{r.costNote ?? "not measured"}</span>}
          </td>
        </>
      ) : (
        <td colSpan={6} className="px-4 py-3 text-fg/80">
          <span className="font-medium text-fg">not measured</span>
          {r.note && <span className="block text-xs">{r.note}</span>}
        </td>
      )}
      <td className="max-w-[16rem] px-4 py-3 text-xs text-fg/80">
        <code className="break-all">{r.source}</code>
      </td>
    </tr>
  );
}

/** The one table: every platform and configuration measured in this repository. */
export function ComparisonTable() {
  return (
    <section aria-labelledby="compare" className="mb-12">
      <h2 id="compare" className="mb-1 text-xl font-medium text-fg">
        Every tool and setup we measured
      </h2>
      <p className="mb-4 max-w-3xl text-sm leading-relaxed text-fg/80">
        Grouped by test set. Compare rows only inside one group: each group is a different set of pull requests. A
        tool we did not measure says <b>not measured</b>; we never estimate a competitor's score.
      </p>
      <div className="card overflow-x-auto">
        <table className="w-full min-w-[1100px] text-left text-sm">
          <caption className="sr-only">Measured accuracy and cost of Ido and other reviewers, by test set</caption>
          <thead className="border-b border-fg/10">
            <tr>
              <Th>Tool or setup</Th>
              <Th>Cases</Th>
              <Th>Precision</Th>
              <Th>Recall</Th>
              <Th>F1 (≥ 75%)</Th>
              <Th>False alarms (≤ 15%)</Th>
              <Th>Cost / review</Th>
              <Th>Source file</Th>
            </tr>
          </thead>
          {DATASETS.map((d) => (
            <tbody key={d.id} aria-label={d.title} className="divide-y divide-fg/10 border-t border-fg/15">
              <tr className="bg-fg/[0.04]">
                <th colSpan={8} scope="colgroup" className="px-4 py-3 text-left font-normal">
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-fg">{d.title}</span>
                    <span className="tag text-[11px]">{d.kind === "real" ? "Real PRs" : "Synthetic"}</span>
                    <span className="text-xs text-fg/80">measured {d.measured}</span>
                  </span>
                  <span className="mt-1 block max-w-4xl text-xs leading-relaxed text-fg/80">{d.about}</span>
                </th>
              </tr>
              {ROWS.filter((r) => r.dataset === d.id).map((r) => (
                <CompareRow key={r.name} r={r} />
              ))}
            </tbody>
          ))}
        </table>
      </div>
      <ul className="mt-4 max-w-3xl list-disc space-y-1.5 pl-5 text-sm leading-relaxed text-fg/80">
        <li>
          A comment counts as a hit when it lands within 2 lines of the known bug. Clean means "no known bug", not
          bug-free.
        </li>
        <li>
          AI reviewers vary from run to run: repeat runs of the same setup moved F1 by up to 4 points. Where we ran a
          setup twice, the row says so.
        </li>
        <li>
          The head-to-head ran every tool once, at default settings, on free plans. CodeRabbit's free plan reviewed
          only 11 of the 87 pull requests (9 bugs, 2 clean), so that comparison is small. Paid plans may behave
          differently.
        </li>
        <li>{NOT_YET_RUN}</li>
      </ul>
    </section>
  );
}

function InOneMinute() {
  return (
    <section aria-labelledby="summary" className="rise mb-10">
      <h2 id="summary" className="eyebrow mb-3">
        In one minute
      </h2>
      <dl className="grid gap-3 sm:grid-cols-3">
        <Stat
          label="Known bugs caught, real PRs"
          value="91%"
          hint="Single agent on Sonnet with today's default settings, 240 held-out real PRs (F1 88.1%)."
        />
        <Stat
          label="Clean PRs with a false alarm"
          value="11.5%"
          hint="Same run. For comparison, PR-Agent flagged 74.5% of clean PRs across all 407 real_v2 PRs."
        />
        <Stat label="AI cost per review" value="$0.015" hint="Same run. On Haiku: $0.0015, with F1 83.3%." />
      </dl>
    </section>
  );
}

/** Engineers' smoke runs stored in the database: these need an API key. */
function SmokeRuns() {
  const [page, setPage] = useState(1);
  const [realOnly, setRealOnly] = useState(false);
  const res = useAsync(() => api.benchmark({ page, perPage: 10, includeSimulated: !realOnly }), [page, realOnly]);
  return (
    <section aria-labelledby="smoke">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 id="smoke" className="text-xl font-medium text-fg">
            Smoke harness runs
          </h2>
          <p className="mt-1 max-w-2xl text-sm text-fg/80">
            Quick runs on a tiny dataset that check the measuring machinery still works. Useful for engineers; the tables
            above are the real measure.
          </p>
        </div>
        <label className="flex items-center gap-2 text-sm text-fg/80">
          <input
            type="checkbox"
            className="size-4 accent-white"
            checked={realOnly}
            onChange={(e) => {
              setPage(1);
              setRealOnly(e.target.checked);
            }}
          />
          Hide simulated runs
        </label>
      </div>
      {res.loading && !res.data ? (
        <Loading label="Loading benchmark runs" />
      ) : res.error ? (
        <ErrorState error={res.error} onRetry={res.reload} />
      ) : !res.data || res.data.data.length === 0 ? (
        <Empty title="No benchmark runs yet" icon={FlaskConical}>
          Runs appear here after <code>ido eval run</code> writes them to the database.
        </Empty>
      ) : (
        <>
          <ul className="grid gap-3">
            {res.data.data.map((r) => (
              <RunCard key={r.id} run={r} targets={res.data!.targets} />
            ))}
          </ul>
          <Pager p={res.data.pagination} onPage={setPage} />
        </>
      )}
    </section>
  );
}

export function Benchmark() {
  const { me } = useSession();
  return (
    <>
      <PageHeader
        eyebrow="Measured quality"
        title="Benchmark"
        description="How often Ido is right, how often it raises a false alarm and what a review costs, measured on pull requests whose bugs are known in advance. Ido is compared with PR-Agent, CodeRabbit and static tools alone, on the same pull requests."
      />
      <InOneMinute />
      <MetricLegend />
      <ComparisonTable />

      <h2 className="eyebrow mb-4">More detail, as published by this server</h2>
      <RealWorldSection />
      <IndustryFull />
      <BenchLatestSection />
      {me ? (
        <SmokeRuns />
      ) : (
        <p className="text-sm text-fg/80">
          Engineers' smoke-test runs are listed here for people who are{" "}
          <a className="link" href={href("/repositories")}>
            signed in
          </a>
          .
        </p>
      )}
    </>
  );
}
