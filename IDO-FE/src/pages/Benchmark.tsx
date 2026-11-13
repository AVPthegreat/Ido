import { useState, type ReactNode } from "react";
import { CheckCircle2, FlaskConical, Gauge, Target, XCircle } from "lucide-react";
import { api } from "../api";
import { Empty, ErrorState, Loading, PageHeader, Pager, Term } from "../components/ui";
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
  if (value === null) return <span className="text-white/60">n/a</span>;
  if (target === undefined) return <span className="tabular-nums">{pct(value, 1)}</span>;
  const ok = lowerIsBetter ? value <= target : value >= target;
  return (
    <span className={`inline-flex flex-wrap items-center gap-x-1.5 tabular-nums ${ok ? "text-emerald-300" : "text-rose-300"}`}>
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
        <span className="font-medium text-white">{run.dataset}</span>
        <span className="text-sm text-white/65">{run.model || "unknown model"}</span>
        {run.simulated && (
          <span className="tag" title={GLOSSARY.simulated}>
            Simulated, not a model result
          </span>
        )}
        <span className="ml-auto text-xs text-white/60">{formatDate(run.startedAt)}</span>
      </div>
      <dl className="mt-4 grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
        <div>
          <dt className="mb-1 text-xs text-white/60">F1 (target ≥ {pct(targets.f1)})</dt>
          <dd>
            <Verdict value={h.f1} target={targets.f1} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-white/60">Precision</dt>
          <dd>
            <Verdict value={h.precision} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-white/60">Recall (±2 lines)</dt>
          <dd>
            <Verdict value={h.recall} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-white/60">False-alarm rate (target ≤ {pct(targets.falsePositiveRate)})</dt>
          <dd>
            <Verdict value={h.fpr} target={targets.falsePositiveRate} lowerIsBetter />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-white/60">Line grounding (target ≥ {pct(targets.lineGroundingAccuracy)})</dt>
          <dd>
            <Verdict value={h.grounding} target={targets.lineGroundingAccuracy} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-white/60">Latency (median)</dt>
          <dd className="tabular-nums">{fmtLatency(h.latency)}</dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-white/60">Tokens (median)</dt>
          <dd className="tabular-nums">{h.tokens !== null ? Math.round(h.tokens).toLocaleString() : "n/a"}</dd>
        </div>
        <div>
          <dt className="mb-1 text-xs text-white/60">Cost per PR</dt>
          <dd className="tabular-nums">{h.cost !== null ? `$${h.cost.toFixed(4)}` : "n/a"}</dd>
        </div>
      </dl>
      <details className="mt-4 text-xs">
        <summary className="cursor-pointer text-white/70 hover:text-white">All metrics</summary>
        <pre className="code mt-1.5">{JSON.stringify(run.metrics, null, 2)}</pre>
        <p className="mt-1 text-white/60">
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
    <th scope="col" className="whitespace-nowrap px-4 py-3 text-[11px] font-medium uppercase tracking-[0.14em] text-white/60">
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
        <caption className="px-4 pt-4 text-left text-sm text-white/65">{caption}</caption>
        <thead className="border-b border-white/10">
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
        <tbody className="divide-y divide-white/10">
          {rows.map(({ key, name, help, meta, external, o }) => (
            <tr key={key} className="align-top">
              <th scope="row" className="min-w-[15rem] px-4 py-3.5 font-medium text-white">
                {name}
                {external && <span className="tag ml-2 align-middle">External baseline</span>}
                {help && <span className="block text-xs font-normal text-white/70">{help}</span>}
                {meta && <span className="mt-0.5 block text-xs font-normal text-white/55">{meta}</span>}
              </th>
              <td className="px-4 py-3.5 tabular-nums">
                {o.cases}
                {o.errors > 0 && <span className="block text-xs text-rose-300">{o.errors} error(s)</span>}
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
      <h2 id="bench-real" className="mb-1 text-xl font-medium text-white">
        Real open-source pull requests (real_v1)
      </h2>
      <p className="mb-4 max-w-3xl text-sm leading-relaxed text-white/65">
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
      <h2 id="bench-latest" className="mb-1 text-xl font-medium text-white">
        Known-bug benchmark (bench_v1)
      </h2>
      <p className="mb-4 max-w-3xl text-sm leading-relaxed text-white/65">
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
          <p className="mt-2 text-xs text-white/60">Updated {res.data.updated_at}. {res.data.note}</p>
        </>
      )}
    </section>
  );
}

function Legend() {
  const items: [string, keyof typeof GLOSSARY][] = [
    ["Precision", "precision"],
    ["Recall", "recall"],
    ["F1", "f1"],
    ["False-alarm rate", "fpr"],
    ["Line grounding", "grounding"],
    ["Cost per PR", "cost"],
  ];
  return (
    <section aria-labelledby="legend" className="rise mb-10">
      <h2 id="legend" className="eyebrow mb-3">
        How to read the numbers
      </h2>
      <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {items.map(([label, k]) => (
          <div key={k} className="card p-4">
            <dt className="text-sm font-medium text-white">{label}</dt>
            <dd className="mt-1 text-sm leading-relaxed text-white/70">{GLOSSARY[k]}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-white/75">
        <span className="inline-flex items-center gap-1.5">
          <Target aria-hidden size={15} /> Targets:
        </span>
        <span>F1 at least 75%</span>
        <span>False alarms at most 15%</span>
        <span>Line grounding at least 98%</span>
        <span className="inline-flex items-center gap-1 text-emerald-300">
          <CheckCircle2 aria-hidden size={14} /> meets target
        </span>
        <span className="inline-flex items-center gap-1 text-rose-300">
          <XCircle aria-hidden size={14} /> below target
        </span>
      </p>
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
          <h2 id="smoke" className="text-xl font-medium text-white">
            Smoke harness runs
          </h2>
          <p className="mt-1 max-w-2xl text-sm text-white/65">
            Quick runs on a tiny dataset that check the measuring machinery still works. Useful for engineers; the tables
            above are the real measure.
          </p>
        </div>
        <label className="flex items-center gap-2 text-sm text-white/80">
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
        description="How often Ido is right, how fast it is and what a review costs, measured on pull requests whose bugs are known in advance: 87 real open-source changes, and 45 hand-built cases. Use it to judge how much to trust Ido's comments."
      />
      <Legend />
      <RealWorldSection />
      <BenchLatestSection />
      {me ? (
        <SmokeRuns />
      ) : (
        <p className="text-sm text-white/65">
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
