import { useState } from "react";
import { api } from "../api";
import { Empty, ErrorState, Loading, PageHeader, Pager } from "../components/ui";
import { formatDate, pct, useAsync } from "../lib";
import type { BenchmarkRun } from "../types";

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
        Results of the evaluation harness on the known-bug dataset, against the project targets: F1 ≥ 75%,
        false-positive rate ≤ 15%, line grounding ≥ 98%.
      </p>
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
