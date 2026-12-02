import { useState, type ReactNode } from "react";
import { Lock, Wallet } from "lucide-react";
import { api } from "../api";
import { ChartCard, Columns, HBars, INK, longDay, MODE_COLOR, PeriodPicker, shortDay } from "../components/charts";
import { Empty, ErrorState, Loading, Note, PageHeader, Stat } from "../components/ui";
import { href, useAsync } from "../lib";
import type { Spend, SpendWindow } from "../types";

/** Dollars, with enough digits that a one-cent review does not read as $0.00. */
export function usd(v: number | null | undefined): string {
  if (v === null || v === undefined) return "n/a";
  if (v === 0) return "$0";
  if (Math.abs(v) < 1) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
}

const ROLE_LABEL: Record<string, string> = {
  reviewer: "Reviewer (single pipeline)",
  triage: "Triage",
  security: "Security agent",
  logic: "Logic agent",
  quality: "Quality agent",
  verifier: "Verifier",
  judge: "Judge",
  fix: "One-click fix",
};

function CapMeter({ label, w }: { label: string; w: SpendWindow }) {
  if (w.cap === null || w.cap <= 0)
    return <Stat label={label} value={usd(w.spent)} hint="Your repositories only · not affected by the period" />;
  const share = Math.min(1, w.spent / w.cap);
  const tone = share >= 0.9 ? "bg-danger" : share >= 0.7 ? "bg-warn" : "bg-ok";
  return (
    <div className="card p-4 sm:p-5">
      <dt className="eyebrow">{label}</dt>
      <dd className="font-display mt-2 text-3xl font-semibold tracking-tight text-fg">{usd(w.spent)}</dd>
      <div
        role="progressbar"
        aria-label={`${label}: share of the cap used`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(share * 100)}
        className="mt-3 h-1.5 overflow-hidden rounded-full bg-fg/10"
      >
        <span className={`block h-full rounded-full ${tone}`} style={{ width: `${share * 100}%` }} />
      </div>
      <p className="mt-1 text-xs text-fg/80">
        {Math.round(share * 100)}% of the {usd(w.cap)} cap · {usd(w.remaining)} left
      </p>
      <p className="text-xs text-fg/70">Not affected by the period</p>
    </div>
  );
}

function DailyCharts({ s }: { s: Spend }) {
  const since = s.spendTrackingSince?.slice(0, 10) ?? null;
  // a day before spend tracking began is "not tracked", never $0
  const cost = s.daily.map((d) => ({
    label: d.date,
    values: { cost: since && d.date < since ? null : d.costUsd },
  }));
  const total = s.daily.reduce((a, d) => a + d.costUsd, 0);
  const peak = s.daily.reduce<Spend["daily"][number] | null>((b, d) => (d.costUsd > (b?.costUsd ?? 0) ? d : b), null);
  const hasAll = s.daily.some((d) => d.allReviews !== undefined);
  const allTotal = s.daily.reduce((a, d) => a + (d.allReviews ?? d.reviews), 0);
  const aiTotal = s.daily.reduce((a, d) => a + d.reviews, 0);
  return (
    <div className="mt-10 grid gap-10 lg:grid-cols-2">
      <ChartCard
        id="reviews-per-day"
        title="Reviews per day (UTC)"
        explain={
          hasAll
            ? "Every review Ido ran, and how many of them used the AI. Only AI reviews cost money."
            : "Reviews that used the AI each day (the only ones that cost money)."
        }
      >
        <Columns
          data={s.daily.map((d) => ({
            label: d.date,
            values: (hasAll
              ? { ai: d.reviews, other: Math.max(0, (d.allReviews ?? d.reviews) - d.reviews) }
              : { ai: d.reviews }) as Record<string, number>,
          }))}
          series={
            hasAll
              ? [
                  { key: "ai", label: "AI reviews", color: MODE_COLOR.ai },
                  { key: "other", label: "Free static-only or skipped", color: MODE_COLOR.staticOnlyOther },
                ]
              : [{ key: "ai", label: "AI reviews", color: MODE_COLOR.ai }]
          }
          summary={
            hasAll
              ? `Reviews per day over ${s.days} days: ${allTotal} in total, ${aiTotal} of them with the AI.`
              : `AI reviews per day over ${s.days} days: ${aiTotal} in total.`
          }
        />
      </ChartCard>
      <ChartCard id="per-day" title="Spend per day (UTC)" explain="What the AI reviews cost each day.">
        <Columns
          data={cost}
          series={[{ key: "cost", label: "Spend", color: INK }]}
          format={usd}
          summary={`Daily spend over ${s.daily.length} days: ${usd(total)} in total${
            peak ? `, highest day ${shortDay(peak.date)} at ${usd(peak.costUsd)}` : ""
          }.`}
        />
      </ChartCard>
    </div>
  );
}

function ByRepository({ rows }: { rows: Spend["byRepository"] }) {
  return (
    <ChartCard
      id="per-repo"
      className="mt-10"
      title="Spend by repository"
      explain="Total model spend per repository in the period, with its reviews and the average cost of one review there."
    >
      <HBars
        mono
        firstColumn="Repository"
        valueLabel="Spend"
        format={usd}
        rows={rows.map((r) => ({
          key: String(r.repositoryId),
          label: r.fullName,
          href: href(`/repositories/${r.repositoryId}`),
          sub: `${r.reviews} AI review${r.reviews === 1 ? "" : "s"}${r.fixes ? ` · ${r.fixes} fix${r.fixes === 1 ? "" : "es"}` : ""} · ${usd(r.avgReviewUsd)} per review`,
          values: { cost: r.costUsd },
        }))}
        series={[{ key: "cost", label: "Spend", color: INK }]}
        summary={`Spend by repository: ${rows
          .slice(0, 3)
          .map((r) => `${r.fullName} ${usd(r.costUsd)}`)
          .join(", ")}.`}
      />
    </ChartCard>
  );
}

function CostPerReview({ s }: { s: Spend }) {
  const r = s.reviews;
  return (
    <section aria-labelledby="per-review" className="mt-10">
      <h2 id="per-review" className="eyebrow mb-1">
        Cost of one AI review
      </h2>
      <p className="mb-3 text-sm text-fg/80">
        What a single AI review costs, against the hard cap of {usd(s.caps.perReviewUsd)} per review. Static-only
        reviews cost nothing and are not counted here.
      </p>
      <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Average" value={usd(r.avgUsd)} hint={`Over ${r.count} AI review${r.count === 1 ? "" : "s"}`} />
        <Stat label="Median" value={usd(r.medianUsd)} hint="Half cost less than this" />
        <Stat label="Most expensive" value={usd(r.maxUsd)} hint={`Cap ${usd(s.caps.perReviewUsd)} per review`} />
        <Stat
          label="AI review spend"
          value={usd(r.totalUsd)}
          hint={
            r.repoContextReviews
              ? `Of which repository context about ${usd(r.repoContextUsd ?? 0)} (${(r.repoContextTokens ?? 0).toLocaleString()} extra input tokens)`
              : "Reviews only; one-click fixes are counted per repository"
          }
        />
      </dl>
    </section>
  );
}

/** The honest context that keeps the numbers from being misread. */
function HonestNotes({ s }: { s: Spend }) {
  const m = s.reviewModes;
  const today = s.generatedAtUtc.slice(0, 10);
  const minus = (n: number) => new Date(Date.parse(`${today}T00:00:00Z`) - n * 86_400_000).toISOString().slice(0, 10);
  const first = s.firstReviewAt?.slice(0, 10) ?? null;
  const notes: { key: string; title: string; body: ReactNode }[] = [];
  if (m && m.total > 0) {
    const reasons: string[] = [];
    if (m.staticOnlyBudget)
      reasons.push(
        `${m.staticOnlyBudget} stopped at the daily cost cap (${usd(s.caps.perInstallationDayUsd)} per installation per day)`,
      );
    if (m.staticOnlyOversized) reasons.push(`${m.staticOnlyOversized} were too large for an AI review`);
    if (m.staticOnlyOther) reasons.push(`${m.staticOnlyOther} ran static only for another reason`);
    if (m.skipped) reasons.push(`${m.skipped} were skipped`);
    notes.push({
      key: "mix",
      title:
        m.ai === m.total
          ? `All ${m.total} reviews in this period used the AI`
          : `Of ${m.total} reviews in this period only ${m.ai} used the AI`,
      body:
        m.ai === m.total ? (
          "Every review ran the AI agents, so every review is in the spend below."
        ) : (
          <>
            {reasons.length > 0 && <>{reasons.join(", ")}. </>}
            Those ran the free static tools only, which is why the bill is small. The operator can raise the daily cap if more
            reviews should use the AI.
          </>
        ),
    });
  }
  if (first && s.days >= 30 && first >= minus(29)) {
    notes.push({
      key: "same",
      title: "30 and 90 days show the same numbers",
      body: `Ido's first review here was on ${longDay(first)}, inside the last 30 days, so a longer period adds nothing. The filter works; there is simply no earlier activity.`,
    });
  } else if (first && s.days === 7 && first < minus(6)) {
    notes.push({
      key: "same",
      title: "Activity began before this period",
      body: `Ido's first review here was on ${longDay(first)}. Pick 30 or 90 days to see everything.`,
    });
  }
  if (s.spendTrackingSince) {
    notes.push({
      key: "since",
      title: `Spend tracking started on ${longDay(s.spendTrackingSince)}`,
      body: "Days before that read “not tracked”, not $0. Benchmark and evaluation runs made from developer machines are not recorded in this server's spend.",
    });
  }
  if (notes.length === 0) return null;
  return (
    <div className="mt-6 grid gap-3 lg:grid-cols-2">
      {notes.map((n) => (
        <Note key={n.key} title={n.title}>
          {n.body}
        </Note>
      ))}
    </div>
  );
}

function ByRole({ rows }: { rows: Spend["byRoleModel"] }) {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="per-role" className="mt-10">
      <h2 id="per-role" className="eyebrow mb-1">
        Where the money goes
      </h2>
      <p className="mb-3 text-sm text-fg/80">
        Review spend per agent and model. Each agent's model is one setting, so this is where to look before changing
        one.
      </p>
      <div className="card overflow-x-auto">
        <table className="w-full min-w-[34rem] text-left text-sm">
          <thead className="text-xs text-fg/80">
            <tr>
              <th className="px-4 py-3 font-normal">Agent</th>
              <th className="px-4 py-3 font-normal">Model</th>
              <th className="px-4 py-3 text-right font-normal">Calls</th>
              <th className="px-4 py-3 text-right font-normal">Tokens</th>
              <th className="px-4 py-3 text-right font-normal">Spend</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {rows.map((r) => (
              <tr key={`${r.role}|${r.model}`} className="border-t border-fg/10">
                <td className="px-4 py-3 text-fg">{ROLE_LABEL[r.role] ?? r.role}</td>
                <td className="px-4 py-3 font-mono text-[13px]">{r.model}</td>
                <td className="px-4 py-3 text-right">{r.calls}</td>
                <td className="px-4 py-3 text-right">{r.tokens.toLocaleString("en-US")}</td>
                <td className="px-4 py-3 text-right text-fg">{usd(r.costUsd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function Usage() {
  const [days, setDays] = useState<number>(30);
  const spend = useAsync(() => api.spend(days), [days]);
  const s = spend.data;
  const windowSpend = s ? s.daily.reduce((a, d) => a + d.costUsd, 0) : 0;
  // unattributed spend (CLI runs, deleted jobs) is still spend: never call that window empty
  const anySpend = s ? windowSpend > 0 || (s.unattributedUsd ?? 0) > 0 || s.byRepository.length > 0 : false;
  const allReviews = s?.reviewModes?.total ?? null;

  return (
    <>
      <PageHeader
        eyebrow="Cost control"
        title="Usage and spend"
        description="What Ido's AI reviews cost: per day, per repository and per agent, against the spending caps. Static analysis is free and is not counted here."
      >
        <PeriodPicker days={days} onChange={setDays} />
      </PageHeader>

      {spend.error ? (
        <ErrorState error={spend.error} onRetry={spend.reload} />
      ) : !s ? (
        <Loading label="Loading usage" />
      ) : (
        <div aria-busy={spend.loading} className={`transition-opacity ${spend.loading ? "opacity-60" : ""}`}>
          {spend.loading && (
            <p role="status" className="mb-3 text-sm text-fg/80">
              Updating to the last {days} days…
            </p>
          )}
          <p className="mb-3 text-sm text-fg/80">
            Showing the last <b className="text-fg">{s.days} days</b>, {s.windowStartUtc.slice(0, 10)} to{" "}
            {s.generatedAtUtc.slice(0, 10)} (UTC). The first two cards are fixed windows and do not change with the
            period.
          </p>
          <dl className="rise grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <CapMeter label="Today (UTC)" w={s.today} />
            <CapMeter label="This month" w={s.month} />
            <Stat
              label={`Spend, last ${s.days} days`}
              value={usd(windowSpend + (s.unattributedUsd ?? 0))}
              hint={
                s.unattributedUsd
                  ? `Includes ${usd(s.unattributedUsd)} not tied to a repository`
                  : "AI reviews and one-click fixes"
              }
            />
            <Stat
              label={`Reviews, last ${s.days} days`}
              value={allReviews ?? s.reviews.count}
              hint={
                allReviews !== null
                  ? `${s.reviewModes?.ai ?? 0} used the AI; the rest ran free static tools`
                  : `AI reviews · ${usd(s.reviews.totalUsd)} in total`
              }
            />
          </dl>

          {s.scope === "repositories" && (
            <div className="mt-6">
              <Note icon={Lock} title="Showing your repositories only">
                Your key is limited to some repositories, so this page counts only their spend. The shared daily and
                monthly caps, and spend from other teams, are visible to unrestricted keys only.
              </Note>
            </div>
          )}

          <HonestNotes s={s} />

          {!anySpend ? (
            <Empty title={`No model spend in the last ${s.days} days`} icon={Wallet}>
              Every AI review writes its cost here as it runs. Open or update a pull request on a repository where Ido
              is installed, and its cost appears within a minute. If Ido runs with static analysis only, there is
              nothing to pay and this page stays empty.
            </Empty>
          ) : (
            <>
              <DailyCharts s={s} />
              {s.byRepository.length > 0 && <ByRepository rows={s.byRepository} />}
              <CostPerReview s={s} />
              <ByRole rows={s.byRoleModel} />
              {s.unattributedUsd !== null && s.unattributedUsd > 0 && (
                <p className="mt-4 text-xs text-fg/80">
                  {usd(s.unattributedUsd)} in this window is not tied to a repository (local runs from the command
                  line, or a review whose job was deleted).
                </p>
              )}
            </>
          )}
          <p className="mt-8 text-xs text-fg/80">
            Window from {s.windowStartUtc} (UTC). Each model call's cost is computed when it returns, from
            LiteLLM's price list or the price override set on the server.
          </p>
        </div>
      )}
    </>
  );
}
