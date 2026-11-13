import { useState } from "react";
import { api } from "../api";
import { Empty, ErrorState, Loading, PageHeader, Pager } from "../components/ui";
import { formatDate, pct, useAsync } from "../lib";
import type { BenchConfig, BenchmarkRun } from "../types";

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

function Verdict({ value, target, lowerIsBetter = false }: { value: number | null; target?: number; lowerIsBetter?: boolean }) {
  if (value === null) return <span className="text-slate-500">n/a</span>;
  if (target === undefined) return <span>{pct(value, 1)}</span>;
  const ok = lowerIsBetter ? value <= target : value >= target;
  return (
    <span className={ok ? "text-emerald-800 dark:text-emerald-300" : "text-red-800 dark:text-red-300"}>
      {pct(value, 1)} <span className="text-xs">{ok ? "meets target" : "below target"}</span>
    </span>
  );
}

function RunCard({ run, targets }: { run: BenchmarkRun; targets: Record<string, number> }) {
  const h = headline(run.metrics);
  return (
    <li className="card p-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">{run.dataset}</span>
        <span className="text-sm text-slate-600 dark:text-slate-300">{run.model || "unknown model"}</span>
        {run.simulated && (
          <span className="tag" title="Oracle run: checks the harness machinery, not a model">
            Simulated, not a model result
          </span>
        )}
        <span className="ml-auto text-xs text-slate-500 dark:text-slate-400">{formatDate(run.startedAt)}</span>
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
        <div>
          <dt className="text-xs text-slate-500 dark:text-slate-400">F1 (target ≥ {pct(targets.f1)})</dt>
          <dd>
            <Verdict value={h.f1} target={targets.f1} />
          </dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500 dark:text-slate-400">Precision</dt>
          <dd>
            <Verdict value={h.precision} />
          </dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500 dark:text-slate-400">Recall (±2 lines)</dt>
          <dd>
            <Verdict value={h.recall} />
          </dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500 dark:text-slate-400">False-positive rate (target ≤ {pct(targets.falsePositiveRate)})</dt>
          <dd>
            <Verdict value={h.fpr} target={targets.falsePositiveRate} lowerIsBetter />
          </dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500 dark:text-slate-400">Line grounding (target ≥ {pct(targets.lineGroundingAccuracy)})</dt>
          <dd>
            <Verdict value={h.grounding} target={targets.lineGroundingAccuracy} />
          </dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500 dark:text-slate-400">Latency (median)</dt>
          <dd>{h.latency !== null ? `${(h.latency / 1000).toFixed(2)} s` : "n/a"}</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500 dark:text-slate-400">Tokens (median)</dt>
          <dd>{h.tokens !== null ? Math.round(h.tokens).toLocaleString() : "n/a"}</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500 dark:text-slate-400">Cost per PR</dt>
          <dd>{h.cost !== null ? `$${h.cost.toFixed(4)}` : "n/a"}</dd>
        </div>
      </dl>
      <details className="mt-3 text-xs">
        <summary className="cursor-pointer text-slate-600 dark:text-slate-300">All metrics</summary>
        <pre className="code mt-1">{JSON.stringify(run.metrics, null, 2)}</pre>
        <p className="mt-1 text-slate-500">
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

function BenchTable({ configs }: { configs: Record<string, BenchConfig> }) {
  const rows = Object.entries(configs);
  return (
    <div className="card overflow-x-auto p-0">
      <table className="w-full min-w-[720px] text-left text-sm">
        <caption className="p-3 text-left text-sm text-slate-600 dark:text-slate-300">
          Latest measured result per configuration on the labelled known-bug dataset (bench_v1).
        </caption>
        <thead className="border-b border-slate-200 text-xs text-slate-500 dark:border-slate-700 dark:text-slate-400">
          <tr>
            <th scope="col" className="p-3">Configuration</th>
            <th scope="col" className="p-3">Cases</th>
            <th scope="col" className="p-3">Precision</th>
            <th scope="col" className="p-3">Recall</th>
            <th scope="col" className="p-3">F1 (target 75%)</th>
            <th scope="col" className="p-3">FPR, clean PRs (target 15% max)</th>
            <th scope="col" className="p-3">Line grounding (target 98%)</th>
            <th scope="col" className="p-3">p50 latency</th>
            <th scope="col" className="p-3">Cost / PR</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([name, c]) => {
            const o = c.overall;
            return (
              <tr key={name} className="border-b border-slate-100 last:border-0 dark:border-slate-800">
                <th scope="row" className="p-3 font-medium">
                  {CONFIG_LABELS[name] ?? name}
                  <span className="block text-xs font-normal text-slate-500 dark:text-slate-400">
                    {c.model ?? "no LLM"} · {c.split} · {c.run_at}
                  </span>
                </th>
                <td className="p-3">
                  {o.cases}
                  {o.errors > 0 && (
                    <span className="block text-xs text-red-800 dark:text-red-300">{o.errors} error(s)</span>
                  )}
                </td>
                <td className="p-3">
                  <Verdict value={o.precision} />
                </td>
                <td className="p-3">
                  <Verdict value={o.recall} />
                </td>
                <td className="p-3">
                  <Verdict value={o.f1} target={0.75} />
                </td>
                <td className="p-3">
                  <Verdict value={o.fpr_clean_prs} target={0.15} lowerIsBetter />
                </td>
                <td className="p-3">
                  <Verdict value={o.line_grounding} target={0.98} />
                </td>
                <td className="p-3">
                  {o.latency_ms_p50 !== null ? `${(o.latency_ms_p50 / 1000).toFixed(2)} s` : "n/a"}
                </td>
                <td className="p-3">
                  {o.cost_usd_per_review !== null ? `$${o.cost_usd_per_review.toFixed(4)}` : "unknown"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function BenchLatestSection() {
  const res = useAsync(() => api.benchLatest(), []);
  return (
    <section aria-labelledby="bench-latest" className="mb-8">
      <h2 id="bench-latest" className="mb-2 text-lg font-semibold">
        Known-bug benchmark (bench_v1)
      </h2>
      {res.loading && !res.data ? (
        <Loading label="Loading the benchmark summary" />
      ) : res.error ? (
        <ErrorState error={res.error} onRetry={res.reload} />
      ) : !res.data || Object.keys(res.data.configs).length === 0 ? (
        <Empty title="No measured benchmark yet">
          Run <code>ido eval run --config static,single,multi --llm real</code>. Only measured runs are
          shown here, never the offline fake provider.
        </Empty>
      ) : (
        <BenchTable configs={res.data.configs} />
      )}
    </section>
  );
}

export function Benchmark() {
  const [page, setPage] = useState(1);
  const [realOnly, setRealOnly] = useState(false);
  const res = useAsync(() => api.benchmark({ page, perPage: 10, includeSimulated: !realOnly }), [page, realOnly]);
  return (
    <>
      <PageHeader title="Benchmark">
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={realOnly} onChange={(e) => { setPage(1); setRealOnly(e.target.checked); }} />
          Hide simulated runs
        </label>
      </PageHeader>
      <p className="-mt-3 mb-4 text-sm text-slate-600 dark:text-slate-300">
        Results on the known-bug datasets, against the project targets: F1 ≥ 75%, false-positive rate ≤ 15%,
        line grounding ≥ 98%.
      </p>
      <BenchLatestSection />
      <h2 className="mb-2 text-lg font-semibold">Smoke harness runs (tiny dataset)</h2>
      {res.loading && !res.data ? (
        <Loading label="Loading benchmark runs" />
      ) : res.error ? (
        <ErrorState error={res.error} onRetry={res.reload} />
      ) : !res.data || res.data.data.length === 0 ? (
        <Empty title="No benchmark runs yet">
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
    </>
  );
}
