import { useState } from "react";
import { CalendarClock, LayoutDashboard, PlugZap } from "lucide-react";
import { api, ApiError } from "../api";
import {
  ChartCard,
  Columns,
  HBars,
  Line,
  MODE_COLOR,
  PeriodPicker,
  SegmentedBar,
  SEVERITY_COLOR,
  INK,
  count,
  longDay,
  minutes,
  money,
  share,
  shortDay,
  type Series,
} from "../components/charts";
import { Empty, ErrorState, Loading, Note, PageHeader, SeverityBadge, Stat } from "../components/ui";
import { href, SEVERITIES, useAsync } from "../lib";
import type { Overview as OverviewData, ReviewModeCounts, Spend, Summary } from "../types";

type Loaded = { kind: "full"; o: OverviewData } | { kind: "fallback"; summary: Summary; spend: Spend };

/** The overview endpoint is new: on an API that predates it (404), fall back to what exists. */
async function load(days: number): Promise<Loaded> {
  try {
    return { kind: "full", o: await api.overview(days) };
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      const [summary, spend] = await Promise.all([api.summary(), api.spend(days)]);
      return { kind: "fallback", summary, spend };
    }
    throw e;
  }
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

const SEV_SERIES: Series[] = SEVERITIES.map((s) => ({ key: s, label: cap(s), color: SEVERITY_COLOR[s] }));

const RUN_SERIES: Series[] = [
  { key: "ai", label: "AI review", color: MODE_COLOR.ai },
  { key: "static", label: "Static tools only", color: MODE_COLOR.staticOnlyOther },
  { key: "skipped", label: "Skipped", color: MODE_COLOR.skipped },
];

/** The one sentence that explains the review mix (and therefore the bill). */
export function reviewModesTakeaway(m: ReviewModeCounts): string {
  if (m.total === 0) return "No reviews ran in this period.";
  const parts = [`Of ${count(m.total)} reviews, ${count(m.ai)} (${share(m.ai, m.total)}) ran the full AI review.`];
  const reasons: string[] = [];
  if (m.staticOnlyBudget) reasons.push(`${count(m.staticOnlyBudget)} stopped at the daily cost cap`);
  if (m.staticOnlyOversized) reasons.push(`${count(m.staticOnlyOversized)} had diffs too large for an AI review`);
  if (m.staticOnlyOther)
    reasons.push(`${count(m.staticOnlyOther)} ran static only for another reason (configuration or a model error)`);
  if (reasons.length) {
    const list =
      reasons.length > 1 ? `${reasons.slice(0, -1).join(", ")} and ${reasons[reasons.length - 1]}` : reasons[0];
    parts.push(`${list}; those ran the free static tools only.`);
  }
  if (m.skipped) parts.push(`${count(m.skipped)} were skipped (nothing reviewable).`);
  return parts.join(" ");
}

function modeParts(m: ReviewModeCounts) {
  return [
    { key: "ai", label: "AI review", color: MODE_COLOR.ai, dark: true, value: m.ai },
    { key: "budget", label: "Static only: cost cap", color: MODE_COLOR.staticOnlyBudget, value: m.staticOnlyBudget },
    {
      key: "oversized",
      label: "Static only: too large",
      color: MODE_COLOR.staticOnlyOversized,
      dark: true,
      value: m.staticOnlyOversized,
    },
    { key: "other", label: "Static only: other", color: MODE_COLOR.staticOnlyOther, value: m.staticOnlyOther },
    { key: "skipped", label: "Skipped", color: MODE_COLOR.skipped, value: m.skipped },
  ];
}

function busiest<T>(rows: T[], pick: (r: T) => number): T | null {
  let best: T | null = null;
  for (const r of rows) if (pick(r) > 0 && (best === null || pick(r) > pick(best))) best = r;
  return best;
}

function Full({ o }: { o: OverviewData }) {
  const t = o.totals;
  const m = o.reviewModes;
  const start = o.windowStartUtc.slice(0, 10);
  const startedInside = !!o.firstReviewAt && o.firstReviewAt.slice(0, 10) > start;
  const peakReviews = busiest(o.daily, (d) => d.reviews);
  const peakFindings = busiest(o.daily, (d) => d.findings);
  const sevTotal = SEVERITIES.reduce((a, s) => a + (o.findingsBySeverity[s] ?? 0), 0);
  const ttrDays = o.daily.filter((d) => d.medianMinutesToReview !== null);
  const trackedSince = o.spendTrackingSince && o.spendTrackingSince.slice(0, 10) > start ? o.spendTrackingSince : null;
  const parts = modeParts(m);

  if (t.reviews === 0 && t.findings === 0) {
    return (
      <Empty title={`No reviews in the last ${o.days} days`} icon={LayoutDashboard}>
        This page fills in as Ido reviews pull requests: how each review ran, what it found, how fast, and what it cost.
        Open or update a pull request in a repository where the Ido GitHub App is installed, or pick a longer period.
      </Empty>
    );
  }

  return (
    <>
      {startedInside && (
        <div className="mb-6">
          <Note icon={CalendarClock} title={`Ido started reviewing on ${longDay(o.firstReviewAt)}`}>
            The days before that are empty because nothing had happened yet, not because data is missing.
          </Note>
        </div>
      )}

      <dl className="rise grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Stat
          label="PRs reviewed"
          value={count(t.pullRequestsReviewed)}
          hint={`In ${count(t.activeRepositories)} of ${count(t.repositories)} repositories`}
        />
        <Stat label="Reviews" value={count(t.reviews)} hint={`${count(m.ai)} with the AI · one per push reviewed`} />
        <Stat label="Findings" value={count(t.findings)} hint={`${count(t.openFindings)} still open`} />
        <Stat
          label="Clean PRs"
          value={count(t.cleanPullRequests)}
          hint={`${share(t.cleanPullRequests, t.pullRequestsReviewed)} of reviewed PRs had no findings`}
        />
        <Stat
          label="Spend"
          value={money(t.costUsd)}
          hint={
            trackedSince ? `Model calls, tracked since ${longDay(trackedSince)}` : "Model calls only; static tools are free"
          }
        />
      </dl>

      <ChartCard
        id="how-reviews-ran"
        className="mt-10"
        title="How reviews ran, per day"
        explain="Each review either runs the AI agents or, when it cannot, only the free static tools (Semgrep and the like). This mix is what sets the bill."
      >
        <p className="mb-4 text-[15px] font-medium leading-relaxed text-fg">{reviewModesTakeaway(m)}</p>
        <SegmentedBar
          parts={parts}
          summary={`How the ${count(m.total)} reviews in this period ran: ${parts
            .filter((p) => p.value > 0)
            .map((p) => `${p.label} ${count(p.value)}`)
            .join(", ")}.`}
        />
        <div className="mt-6">
          <Columns
            data={o.daily.map((d) => ({
              label: d.date,
              values: { ai: d.aiReviews, static: d.staticOnlyReviews, skipped: d.skippedReviews },
            }))}
            series={RUN_SERIES}
            summary={`Reviews per day over ${o.days} days, split by how they ran.${
              peakReviews ? ` Busiest day ${shortDay(peakReviews.date)} with ${count(peakReviews.reviews)} reviews.` : ""
            }`}
          />
        </div>
      </ChartCard>

      <div className="mt-10 grid gap-10 lg:grid-cols-3">
        <ChartCard
          id="findings-per-day"
          className="lg:col-span-2"
          title="New findings per day, by severity"
          explain={`A finding counts once per pull request, on the day it was first seen.${
            peakFindings ? ` Most in one day: ${count(peakFindings.findings)} on ${shortDay(peakFindings.date)}.` : ""
          }`}
        >
          <Columns
            data={o.daily.map((d) => ({
              label: d.date,
              values: { critical: d.critical, high: d.high, medium: d.medium, low: d.low },
            }))}
            series={SEV_SERIES}
            summary={`New findings per day over ${o.days} days: ${count(t.findings)} in total.`}
          />
        </ChartCard>
        <ChartCard
          id="by-severity"
          title="Findings by severity"
          explain={
            sevTotal
              ? `${share((o.findingsBySeverity.critical ?? 0) + (o.findingsBySeverity.high ?? 0), sevTotal)} are critical or high, the ones worth fixing before merge.`
              : "No findings in this period."
          }
        >
          <HBars
            legend={false}
            firstColumn="Severity"
            valueLabel="Findings"
            rows={SEVERITIES.map((s) => ({
              key: s,
              label: cap(s),
              href: href("/findings", { severity: s }),
              values: { [s]: o.findingsBySeverity[s] ?? 0 },
            }))}
            series={SEV_SERIES}
            summary={`Findings by severity: ${SEVERITIES.map((s) => `${o.findingsBySeverity[s] ?? 0} ${s}`).join(", ")}.`}
          />
        </ChartCard>
      </div>

      <div className="mt-10 grid gap-10 lg:grid-cols-2">
        <ChartCard
          id="top-repos"
          title="Repositories with the most findings"
          explain="Where the risk is concentrated. Open one for its pull requests and settings."
        >
          {o.topRepositories.length === 0 ? (
            <p className="text-sm text-fg/80">No repository had a reviewed pull request in this period.</p>
          ) : (
            <HBars
              mono
              firstColumn="Repository"
              rows={o.topRepositories.map((r) => ({
                key: String(r.repositoryId),
                label: r.fullName,
                href: href(`/repositories/${r.repositoryId}`),
                sub: `${count(r.pullRequests)} PRs · ${count(r.reviews)} reviews · ${money(r.costUsd)}`,
                values: { critical: r.critical, high: r.high, rest: Math.max(0, r.findings - r.critical - r.high) },
              }))}
              series={[
                { key: "critical", label: "Critical", color: SEVERITY_COLOR.critical },
                { key: "high", label: "High", color: SEVERITY_COLOR.high },
                { key: "rest", label: "Medium and low", color: MODE_COLOR.staticOnlyOther },
              ]}
              summary={`Top ${o.topRepositories.length} repositories by findings: ${o.topRepositories
                .slice(0, 3)
                .map((r) => `${r.fullName} ${r.findings}`)
                .join(", ")}.`}
            />
          )}
        </ChartCard>
        <ChartCard
          id="by-category"
          title="Findings by category"
          explain="What kind of problems Ido flags most."
        >
          {o.findingsByCategory.length === 0 ? (
            <p className="text-sm text-fg/80">No findings in this period.</p>
          ) : (
            <HBars
              firstColumn="Category"
              valueLabel="Findings"
              rows={o.findingsByCategory.slice(0, 8).map((c) => ({
                key: c.category,
                label: c.category,
                href: href("/findings", { q: c.category }),
                values: { n: c.count },
              }))}
              series={[{ key: "n", label: "Findings", color: INK }]}
              summary={`Findings by category: ${o.findingsByCategory
                .slice(0, 5)
                .map((c) => `${c.category} ${c.count}`)
                .join(", ")}.`}
            />
          )}
        </ChartCard>
      </div>

      <section aria-labelledby="notable" className="mt-10">
        <h2 id="notable" className="eyebrow mb-1">
          Recent critical and high findings
        </h2>
        <p className="mb-3 text-sm text-fg/80">
          The newest serious problems Ido caught. Open one to read the evidence and decide on it.{" "}
          <a className="link" href={href("/findings")}>
            See all findings
          </a>
        </p>
        {o.notableFindings.length === 0 ? (
          <div className="card p-5 text-sm text-fg/80">No critical or high findings in this period.</div>
        ) : (
          <ul className="card divide-y divide-fg/10">
            {o.notableFindings.slice(0, 8).map((f) => (
              <li key={f.findingId} className="flex flex-col gap-2 p-4 sm:flex-row sm:items-center sm:gap-4">
                <SeverityBadge severity={f.severity} />
                <span className="min-w-0 flex-1">
                  <a className="link block truncate" href={href(`/pulls/${f.pullRequestId}`)} title={f.title}>
                    {f.title}
                  </a>
                  <span className="block truncate text-xs text-fg/80">
                    {f.repository} #{f.pullRequestNumber} ·{" "}
                    <span className="font-mono">
                      {f.filePath}:{f.lineStart}
                    </span>
                  </span>
                </span>
                {f.createdAt && (
                  <time dateTime={f.createdAt} className="shrink-0 text-xs text-fg/80">
                    {shortDay(f.createdAt)}
                  </time>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <ChartCard
        id="time-to-review"
        className="mt-10"
        title="Time to review"
        explain="From a push being queued to Ido's review being finished. Half the reviews were faster than the median, nine in ten faster than p90."
      >
        <dl className="mb-5 grid grid-cols-3 gap-3">
          <div>
            <dt className="text-xs text-fg/80">Median (p50)</dt>
            <dd className="font-display text-2xl font-semibold text-fg">{minutes(o.timeToReview.p50Minutes)}</dd>
          </div>
          <div>
            <dt className="text-xs text-fg/80">p90</dt>
            <dd className="font-display text-2xl font-semibold text-fg">{minutes(o.timeToReview.p90Minutes)}</dd>
          </div>
          <div>
            <dt className="text-xs text-fg/80">Reviews timed</dt>
            <dd className="font-display text-2xl font-semibold text-fg">{count(o.timeToReview.count)}</dd>
          </div>
        </dl>
        {ttrDays.length > 0 ? (
          <Line
            label="Median time to review"
            data={o.daily.map((d) => ({ label: d.date, value: d.medianMinutesToReview }))}
            format={minutes}
            nullText="no finished reviews"
            summary={`Median time to review per day; overall median ${minutes(o.timeToReview.p50Minutes)}, p90 ${minutes(
              o.timeToReview.p90Minutes,
            )}.`}
          />
        ) : (
          <p className="text-sm text-fg/80">No review finished in this period, so there is nothing to time yet.</p>
        )}
      </ChartCard>

      <p className="mt-8 text-xs text-fg/80">
        Period from {start} to {o.generatedAtUtc.slice(0, 10)} (UTC). Reviews count every push Ido reviewed; findings
        count once per pull request.
      </p>
    </>
  );
}

function Fallback({ summary, spend }: { summary: Summary; spend: Spend }) {
  const f = summary.findings;
  const windowSpend = spend.daily.reduce((a, d) => a + d.costUsd, 0);
  const aiReviews = spend.daily.reduce((a, d) => a + d.reviews, 0);
  return (
    <>
      <div className="mb-6">
        <Note icon={PlugZap} title="Charts need the latest Ido API; ask the operator to redeploy">
          This server does not have the overview endpoint yet, so this page shows the totals it can and the spend per
          day. The rest of the dashboard works as usual.
        </Note>
      </div>
      <dl className="rise grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Repositories" value={count(summary.repositories)} hint="With the Ido GitHub App installed" />
        <Stat label="Pull requests" value={count(summary.pullRequests)} hint="All time" />
        <Stat label="Findings" value={count(f.total)} hint={`${count(f.open)} still open · all time`} />
        <Stat
          label={`Spend, last ${spend.days} days`}
          value={money(windowSpend)}
          hint={`${count(aiReviews)} AI reviews`}
        />
      </dl>
      <ChartCard
        id="fb-spend"
        className="mt-10"
        title="Spend per day (UTC)"
        explain="What the AI reviews cost each day. Static tools are free."
      >
        <Columns
          data={spend.daily.map((d) => ({ label: d.date, values: { cost: d.costUsd } }))}
          series={[{ key: "cost", label: "Spend", color: INK }]}
          format={money}
          summary={`Daily spend over ${spend.days} days: ${money(windowSpend)} in total.`}
        />
      </ChartCard>
      {f.total > 0 && (
        <ChartCard id="fb-sev" className="mt-10" title="Findings by severity (all time)">
          <HBars
            legend={false}
            firstColumn="Severity"
            valueLabel="Findings"
            rows={SEVERITIES.map((s) => ({
              key: s,
              label: cap(s),
              href: href("/findings", { severity: s }),
              values: { [s]: f.bySeverity[s] ?? 0 },
            }))}
            series={SEV_SERIES}
            summary={`Findings by severity: ${SEVERITIES.map((s) => `${f.bySeverity[s] ?? 0} ${s}`).join(", ")}.`}
          />
        </ChartCard>
      )}
    </>
  );
}

export function Overview() {
  const [days, setDays] = useState<number>(30);
  const res = useAsync(() => load(days), [days]);
  const d = res.data;
  return (
    <>
      <PageHeader
        eyebrow="Home"
        title="Overview"
        description="What Ido did for your pull requests in the chosen period: how many it reviewed, how each review ran, what it found, how fast, and what it cost."
      >
        <PeriodPicker days={days} onChange={setDays} />
      </PageHeader>
      {res.error ? (
        <ErrorState error={res.error} onRetry={res.reload} />
      ) : !d ? (
        <Loading label="Loading the overview" />
      ) : (
        <div aria-busy={res.loading} className={`transition-opacity ${res.loading ? "opacity-60" : ""}`}>
          {res.loading && (
            <p role="status" className="mb-3 text-sm text-fg/80">
              Updating to the last {days} days…
            </p>
          )}
          {d.kind === "full" ? <Full o={d.o} /> : <Fallback summary={d.summary} spend={d.spend} />}
        </div>
      )}
    </>
  );
}
