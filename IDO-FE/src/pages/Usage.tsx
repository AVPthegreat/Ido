import { useState } from "react";
import { Lock, Wallet } from "lucide-react";
import { api } from "../api";
import { Empty, ErrorState, Loading, Note, PageHeader, Stat } from "../components/ui";
import { useAsync } from "../lib";
import type { Spend, SpendWindow } from "../types";

const WINDOWS = [7, 30, 90] as const;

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
  if (w.cap === null || w.cap <= 0) return <Stat label={label} value={usd(w.spent)} hint="Your repositories only" />;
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
    </div>
  );
}

function DailyChart({ daily }: { daily: Spend["daily"] }) {
  const peak = Math.max(...daily.map((d) => d.costUsd), 0);
  const total = daily.reduce((a, d) => a + d.costUsd, 0);
  const active = daily.filter((d) => d.costUsd > 0);
  return (
    <section aria-labelledby="per-day" className="mt-10">
      <h2 id="per-day" className="eyebrow mb-3">
        Spend per day (UTC)
      </h2>
      <div className="card p-4">
        <div
          role="img"
          aria-label={`Daily spend over ${daily.length} days: ${usd(total)} in total, highest day ${usd(peak)}.`}
          className="flex h-32 items-end gap-[2px]"
        >
          {daily.map((d) => (
            <span
              key={d.date}
              title={`${d.date}: ${usd(d.costUsd)}, ${d.reviews} review(s)`}
              className="flex-1 rounded-t-sm bg-fg/60"
              style={{ height: peak > 0 && d.costUsd > 0 ? `${Math.max(3, (d.costUsd / peak) * 100)}%` : "1px" }}
            />
          ))}
        </div>
        <div className="mt-2 flex justify-between text-xs text-fg/80">
          <span>{daily[0]?.date}</span>
          <span>{daily[daily.length - 1]?.date}</span>
        </div>
        {active.length > 0 && (
          <details className="mt-3 text-sm">
            <summary className="cursor-pointer text-fg/85">Show the days as a table</summary>
            <table className="mt-2 w-full text-left">
              <thead className="text-xs text-fg/80">
                <tr>
                  <th className="py-1 font-normal">Day</th>
                  <th className="py-1 text-right font-normal">Reviews</th>
                  <th className="py-1 text-right font-normal">Model calls</th>
                  <th className="py-1 text-right font-normal">Spend</th>
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {active.map((d) => (
                  <tr key={d.date} className="border-t border-fg/10">
                    <td className="py-1">{d.date}</td>
                    <td className="py-1 text-right">{d.reviews}</td>
                    <td className="py-1 text-right">{d.calls}</td>
                    <td className="py-1 text-right">{usd(d.costUsd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        )}
      </div>
    </section>
  );
}

function ByRepository({ rows }: { rows: Spend["byRepository"] }) {
  return (
    <section aria-labelledby="per-repo" className="mt-10">
      <h2 id="per-repo" className="eyebrow mb-3">
        By repository
      </h2>
      <div className="card overflow-x-auto">
        <table className="w-full min-w-[34rem] text-left text-sm">
          <thead className="text-xs text-fg/80">
            <tr>
              <th className="px-4 py-3 font-normal">Repository</th>
              <th className="px-4 py-3 text-right font-normal">Reviews</th>
              <th className="px-4 py-3 text-right font-normal">Fixes</th>
              <th className="px-4 py-3 text-right font-normal">Average review</th>
              <th className="px-4 py-3 text-right font-normal">Spend</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {rows.map((r) => (
              <tr key={r.repositoryId} className="border-t border-fg/10">
                <td className="px-4 py-3 font-mono text-[13px] text-fg">{r.fullName}</td>
                <td className="px-4 py-3 text-right">{r.reviews}</td>
                <td className="px-4 py-3 text-right">{r.fixes}</td>
                <td className="px-4 py-3 text-right">{usd(r.avgReviewUsd)}</td>
                <td className="px-4 py-3 text-right text-fg">{usd(r.costUsd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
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

  return (
    <>
      <PageHeader
        eyebrow="Cost control"
        title="Usage and spend"
        description="What Ido's model calls cost: per day, per repository and per agent, against the spending caps. Static analysis is free and is not counted here."
      >
        <div role="group" aria-label="Time window" className="flex gap-1">
          {WINDOWS.map((w) => (
            <button
              key={w}
              type="button"
              aria-pressed={days === w}
              className={days === w ? "btn-secondary" : "btn-ghost"}
              onClick={() => setDays(w)}
            >
              {w} days
            </button>
          ))}
        </div>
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
          <dl className="rise grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <CapMeter label="Today (UTC)" w={s.today} />
            <CapMeter label="This month" w={s.month} />
            <Stat
              label={`Reviews, last ${s.days} days`}
              value={s.reviews.count}
              hint={
                s.reviews.repoContextReviews
                  ? `${usd(s.reviews.totalUsd)} in total, of which repository context about ${usd(s.reviews.repoContextUsd ?? 0)} (${(s.reviews.repoContextTokens ?? 0).toLocaleString()} extra input tokens)`
                  : `${usd(s.reviews.totalUsd)} in total`
              }
            />
            <Stat
              label="Average review"
              value={usd(s.reviews.avgUsd)}
              hint={
                s.reviews.count
                  ? `Median ${usd(s.reviews.medianUsd)} · highest ${usd(s.reviews.maxUsd)} · cap ${usd(s.caps.perReviewUsd)}`
                  : `Cap per review ${usd(s.caps.perReviewUsd)}`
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

          {!anySpend ? (
            <Empty title={`No model spend in the last ${s.days} days`} icon={Wallet}>
              Every AI review writes its cost here as it runs. Open or update a pull request on a repository where Ido
              is installed, and its cost appears within a minute. If Ido runs with static analysis only, there is
              nothing to pay and this page stays empty.
            </Empty>
          ) : (
            <>
              <DailyChart daily={s.daily} />
              {s.byRepository.length > 0 && <ByRepository rows={s.byRepository} />}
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
