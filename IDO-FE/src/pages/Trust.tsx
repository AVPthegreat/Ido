import { useState, type ReactNode } from "react";
import { ExternalLink, Lock, ShieldCheck } from "lucide-react";
import { api } from "../api";
import { PeriodPicker } from "../components/charts";
import { Empty, ErrorState, Loading, Note, PageHeader } from "../components/ui";
import { href, pct, useAsync } from "../lib";
import BENCH from "../trustBenchmarks.json";
import type { Trust as TrustData } from "../types";
import { usd } from "./Usage";

const REPO = BENCH.repoUrl;
/** Where each number's definition and exact query live. */
export const DOC = (anchor: string) => `${REPO}docs/trust.md#${anchor}`;

const NOT_MEASURED = "not measured";

/** Minutes, or seconds when under one minute. null: not measured. */
export function duration(minutes: number | null): string {
  if (minutes === null) return NOT_MEASURED;
  if (minutes < 1) return `${Math.round(minutes * 60)} s`;
  if (minutes < 120) return `${minutes.toFixed(1)} min`;
  return `${(minutes / 60).toFixed(1)} h`;
}

interface Source {
  /** Definition and query (docs/trust.md anchor). */
  doc: string;
  /** Where to see the rows in the dashboard, when a page lists them. */
  page?: { label: string; to: string };
}

/** One number, what it means, and the links to where it comes from. */
function Tile({ label, value, hint, source }: { label: string; value: ReactNode; hint?: ReactNode; source: Source }) {
  return (
    <div className="card flex flex-col p-4 sm:p-5">
      <dt className="eyebrow">{label}</dt>
      <dd className="font-display mt-2 text-3xl font-semibold tracking-tight text-fg">{value}</dd>
      {hint && <p className="mt-1 text-xs text-fg/80">{hint}</p>}
      <p className="mt-auto flex flex-wrap gap-x-3 pt-2 text-xs">
        <a className="link inline-flex items-center gap-1" href={DOC(source.doc)} target="_blank" rel="noreferrer">
          How it is counted
          <ExternalLink aria-hidden size={11} />
          <span className="sr-only">: {label} (opens docs on GitHub)</span>
        </a>
        {source.page && (
          <a className="link" href={source.page.to}>
            {source.page.label}
            <span className="sr-only"> ({label})</span>
          </a>
        )}
      </p>
    </div>
  );
}

function Block({ id, title, explain, children }: { id: string; title: string; explain: ReactNode; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="mt-10">
      <h2 id={id} className="eyebrow mb-1">
        {title}
      </h2>
      <p className="mb-3 max-w-3xl text-sm text-fg/80">{explain}</p>
      {children}
    </section>
  );
}

function Rows({ caption, rows, source }: { caption: string; rows: [string, number, string?][]; source: string }) {
  return (
    <div className="card mt-3 overflow-x-auto">
      <table className="w-full text-left text-sm">
        <caption className="px-4 pt-3 text-left text-xs text-fg/80">
          {caption} ·{" "}
          <a className="link" href={DOC(source)} target="_blank" rel="noreferrer">
            query
          </a>
        </caption>
        <thead className="text-xs text-fg/80">
          <tr>
            <th scope="col" className="px-4 py-2 font-normal">
              Outcome
            </th>
            <th scope="col" className="px-4 py-2 text-right font-normal">
              Count
            </th>
          </tr>
        </thead>
        <tbody className="tabular-nums">
          {rows.map(([label, n, note]) => (
            <tr key={label} className="border-t border-fg/10">
              <th scope="row" className="px-4 py-2 font-normal text-fg">
                {label}
                {note && <span className="block text-xs text-fg/70">{note}</span>}
              </th>
              <td className="px-4 py-2 text-right text-fg">{n}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Findings({ t }: { t: TrustData }) {
  const p = t.findings.proof;
  const v = p.humanVerdicts;
  const precision =
    p.precision !== null ? pct(p.precision, 0) : p.proven === 0 ? "no proven findings" : "no human verdict yet";
  return (
    <Block
      id="trust-proof"
      title="1 · Findings and proof"
      explain="Findings Ido posted as inline comments. For each serious one (critical or high) Ido can write a small test and run it in a locked sandbox: PROVEN means the test fails on the pull request and passes on the base branch, and the test is attached to the comment."
    >
      <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Tile
          label="Findings posted"
          value={t.findings.posted}
          hint={`${p.serious} serious (critical or high)`}
          source={{ doc: "findings-posted", page: { label: "See them", to: href("/acceptance") } }}
        />
        <Tile
          label="Proven (failing test attached)"
          value={p.proven}
          hint={p.serious ? `${pct(p.proven / p.serious, 0)} of serious findings` : "No serious findings"}
          source={{ doc: "proof-outcomes" }}
        />
        <Tile
          label="Not proven or skipped"
          value={p.notProven + p.error + p.skipped + p.timeBudgetStopped + p.notAttempted}
          hint={`${p.notProven} not proven · ${p.skipped} skipped · ${p.notAttempted + p.timeBudgetStopped} not attempted`}
          source={{ doc: "proof-outcomes" }}
        />
        <Tile
          label="Proof precision"
          value={precision}
          hint={
            v.decided
              ? `${v.accepted} of ${v.decided} proven findings with a human verdict were confirmed`
              : "Counted only where a human marked the finding"
          }
          source={{ doc: "proof-precision" }}
        />
      </dl>
      {p.serious > 0 && (
        <Rows
          caption={`What happened to the ${p.serious} serious findings`}
          source="proof-outcomes"
          rows={[
            ["Proven", p.proven, "the attached test fails on the pull request"],
            ["Not proven", p.notProven, "the test did not show the bug; the finding stays an opinion"],
            ["Error", p.error, "the model call, the snapshot or the sandbox failed"],
            ["Skipped: sandbox unavailable", p.skippedByReason.sandboxUnavailable],
            ["Skipped: budget cap", p.skippedByReason.budget, "per-review attempt or cost cap"],
            ["Skipped: no runner for the language", p.skippedByReason.noRunner],
            ["Skipped: other", p.skippedByReason.other],
            ["Stopped by the review's time budget", p.timeBudgetStopped],
            ["Not attempted", p.notAttempted, "proof is off for the repository, or it ran before proof existed"],
          ]}
        />
      )}
    </Block>
  );
}

function Silence({ t }: { t: TrustData }) {
  const s = t.silence;
  return (
    <Block
      id="trust-silence"
      title="2 · Pull requests with no inline comments"
      explain="A reviewer that comments on everything gets muted. When Ido finds nothing it posts one “Nothing found” line with a receipt (findings, cost, model, time) and no inline comments. Ido cannot tell here which of your pull requests were really clean, so this is not a false-alarm rate: the share of known-clean pull requests that still got a comment is in the Benchmarks block (5)."
    >
      <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Tile
          label="Pull requests with no inline comments"
          value={s.silentShare !== null ? pct(s.silentShare, 0) : "no reviews"}
          hint={`${s.silentPullRequests} of ${s.reviewedPullRequests} pull requests`}
          source={{ doc: "silence", page: { label: "Pull requests", to: href("/pulls") } }}
        />
        <Tile
          label="“Nothing found” receipts"
          value={s.nothingFoundReviews}
          hint={`Of ${s.postedReviews} posted reviews: the run kept no finding`}
          source={{ doc: "nothing-found" }}
        />
        <Tile
          label="Incomplete reviews"
          value={s.incompleteReviews}
          hint={`Of ${s.postedReviews} posted reviews: Ido could not finish (model down, budget spent, pull request too big). Not counted as “Nothing found” or as no inline comments`}
          source={{ doc: "incomplete-reviews" }}
        />
        <Tile
          label="Reviews posted"
          value={s.postedReviews}
          hint="Every push Ido reviewed and posted on"
          source={{ doc: "silence", page: { label: "Audit trail", to: href("/audit") } }}
        />
      </dl>
    </Block>
  );
}

function Cost({ t }: { t: TrustData }) {
  const c = t.cost;
  const ttfc = c.timeToFirstComment;
  const reviewed = t.silence.postedReviews > 0;
  return (
    <Block
      id="trust-cost"
      title="3 · Cost and speed"
      explain="Model spend recorded per call and attributed to the review that made it. Time to first comment runs from Ido queueing the review job that posted the pull request's first review to that review being posted (not from the pull request being opened)."
    >
      <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Tile
          label="Total review spend"
          value={usd(c.totalUsd)}
          hint={`${c.aiReviews} AI review${c.aiReviews === 1 ? "" : "s"}`}
          source={{ doc: "cost", page: { label: "Usage", to: href("/usage") } }}
        />
        <Tile
          label="Median per review"
          value={c.medianUsd !== null ? usd(c.medianUsd) : reviewed ? NOT_MEASURED : "no reviews"}
          hint="Half of the AI reviews cost less"
          source={{ doc: "cost" }}
        />
        <Tile
          label="Time to first comment, p50"
          value={ttfc.count ? duration(ttfc.p50Minutes) : reviewed ? NOT_MEASURED : "no reviews"}
          hint={`Over ${ttfc.count} pull request${ttfc.count === 1 ? "" : "s"}`}
          source={{ doc: "time-to-first-comment" }}
        />
        <Tile
          label="Time to first comment, p90"
          value={ttfc.count ? duration(ttfc.p90Minutes) : reviewed ? NOT_MEASURED : "no reviews"}
          hint="9 in 10 pull requests got their first review faster"
          source={{ doc: "time-to-first-comment" }}
        />
      </dl>
    </Block>
  );
}

function Money({ t }: { t: TrustData }) {
  const m = t.moneyGuard;
  const l = m.byLevel;
  return (
    <Block
      id="trust-money"
      title="4 · Money and data-loss guard"
      explain="Rules for payment webhooks without idempotency, double charges, float money, and migrations that drop or rename data. Each checked pull request gets a risk level."
    >
      {m.checkedPullRequests === 0 ? (
        <p className="card p-4 text-sm text-fg/80">
          The guard did not check any pull request in this period ({m.reviewedPullRequests} reviewed). It runs when the
          server sets <code>IDO_MONEYGUARD_ENABLED=true</code>.{" "}
          <a className="link" href={DOC("money-guard")} target="_blank" rel="noreferrer">
            How it is counted
          </a>
        </p>
      ) : (
        <Rows
          caption={`Risk level of the ${m.checkedPullRequests} pull requests the guard checked (of ${m.reviewedPullRequests} reviewed)`}
          source="money-guard"
          rows={[
            [
              "High",
              l.high,
              "a high or critical money/data finding on changed lines (rules only; the posted summary may be higher)",
            ],
            ["Incomplete", l.incomplete, "some files were not checked (size or time limit)"],
            ["Low", l.low, "touches money or migration code, or a lower finding"],
            ["None", l.none, "nothing money- or schema-related changed"],
            ...(l.other
              ? [["Other / unknown", l.other, "a level this page does not know"] as [string, number, string]]
              : []),
          ]}
        />
      )}
    </Block>
  );
}

type Metric = keyof typeof BENCH.metrics;

function fmtMetric(metric: string, v: number | undefined): string {
  if (v === undefined) return NOT_MEASURED;
  return metric === "cost_usd_per_review" ? usd(v) : pct(v, 1);
}

function Benchmarks() {
  const metrics = Object.keys(BENCH.metrics) as Metric[];
  const martian = BENCH.martian;
  return (
    <Block
      id="trust-bench"
      title="5 · Benchmarks"
      explain="Measured offline on fixed datasets, not on your repositories, and fixed until the next committed run. Every value is copied from a result file in the repository; a test fails if they ever differ."
    >
      <div className="grid gap-4">
        {BENCH.blocks.map((b) => (
          <div key={b.id} className="card overflow-x-auto">
            <table className="w-full min-w-[36rem] text-left text-sm">
              <caption className="px-4 pt-3 text-left">
                <span className="block font-medium text-fg">{b.title}</span>
                <span className="block text-xs text-fg/80">
                  {b.about} Measured {b.measured}. Source:{" "}
                  <a className="link font-mono" href={`${REPO}${b.source}`} target="_blank" rel="noreferrer">
                    {b.source}
                  </a>{" "}
                  ·{" "}
                  <a className="link" href={`${REPO}${b.report}`} target="_blank" rel="noreferrer">
                    report
                  </a>
                </span>
              </caption>
              <thead className="text-xs text-fg/80">
                <tr>
                  <th scope="col" className="px-4 py-2 font-normal">
                    Reviewer
                  </th>
                  {metrics.map((k) => (
                    <th key={k} scope="col" className="px-4 py-2 text-right font-normal">
                      {BENCH.metrics[k]}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {b.rows.map((r) => (
                  <tr key={r.name} className="border-t border-fg/10">
                    <th scope="row" className="px-4 py-2 font-normal text-fg">
                      {r.name}
                    </th>
                    {metrics.map((k) => (
                      <td key={k} className="px-4 py-2 text-right">
                        {fmtMetric(k, (r.values as Partial<Record<Metric, number>>)[k])}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
        <div className="card p-4 text-sm">
          <p className="font-medium text-fg">{martian.title}</p>
          <p className="mt-1 text-fg/80">
            <b className="text-fg">{martian.status === "pending" ? "Run pending." : "Measured."}</b> {martian.note}{" "}
            <a className="link" href={`${REPO}${martian.doc}`} target="_blank" rel="noreferrer">
              How it will be run
            </a>
          </p>
        </div>
      </div>
    </Block>
  );
}

export function Trust() {
  const [days, setDays] = useState<number>(30);
  const res = useAsync(() => api.trust(days), [days]);
  const t = res.data;
  const nothing = t ? t.silence.postedReviews === 0 && t.findings.posted === 0 && t.cost.aiReviews === 0 : false;
  return (
    <>
      <PageHeader
        eyebrow="Proof, not opinions"
        title="Trust"
        description="The numbers behind Ido's claims, from the rows Ido stores for your repositories. Each one links to its definition and exact query. Nothing here is estimated."
      >
        <PeriodPicker days={days} onChange={setDays} />
      </PageHeader>
      {res.error ? (
        <ErrorState error={res.error} onRetry={res.reload} />
      ) : !t ? (
        <Loading label="Loading the trust numbers" />
      ) : (
        <div aria-busy={res.loading} className={`transition-opacity ${res.loading ? "opacity-60" : ""}`}>
          {res.loading && (
            <p role="status" className="mb-3 text-sm text-fg/80">
              Updating to the last {days} days…
            </p>
          )}
          <p className="mb-3 text-sm text-fg/80">
            Showing the last <b className="text-fg">{t.days} days</b>, {t.windowStartUtc} to{" "}
            {t.generatedAtUtc.slice(0, 10)} (UTC).
          </p>
          {t.scope === "repositories" && (
            <Note icon={Lock} title="Showing your repositories only">
              Your key is limited to some repositories, so every number here counts only theirs.
            </Note>
          )}
          {nothing ? (
            <Empty title={`No reviews yet in the last ${t.days} days`} icon={ShieldCheck}>
              These numbers fill in as Ido reviews pull requests. Open or update a pull request on a repository where Ido
              is installed, or pick a longer period.
            </Empty>
          ) : (
            <>
              <Findings t={t} />
              <Silence t={t} />
              <Cost t={t} />
              <Money t={t} />
            </>
          )}
        </div>
      )}
      <Benchmarks />
    </>
  );
}
