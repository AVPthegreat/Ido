import { useState } from "react";
import { CheckCheck, HelpCircle, Lock } from "lucide-react";
import { api } from "../api";
import { ChartCard, Columns, longDay, PeriodPicker, type Series } from "../components/charts";
import { Empty, ErrorState, Loading, Note, PageHeader, Stat } from "../components/ui";
import { href, useAsync } from "../lib";
import type { Acceptance as AcceptanceData, AcceptanceCounts, AcceptanceOutcome } from "../types";

/** A 0..1 rate as a whole percentage; "n/a" while nothing is decided. */
export function pct(v: number | null | undefined): string {
  if (v === null || v === undefined) return "n/a";
  return `${Math.round(v * 100)}%`;
}

const OUTCOME_LABEL: Record<AcceptanceOutcome | "open", string> = {
  accepted: "Accepted",
  fixed: "Fixed",
  dismissed: "Dismissed",
  rejected: "False positive",
  ignored: "Ignored",
  open: "Open",
};

// Same order everywhere: what developers acted on first, then what they turned down.
const SEGMENTS: { key: keyof AcceptanceCounts & (AcceptanceOutcome | "open"); cls: string }[] = [
  { key: "accepted", cls: "bg-ok" },
  { key: "fixed", cls: "bg-ok/60" },
  { key: "dismissed", cls: "bg-warn" },
  { key: "rejected", cls: "bg-danger" },
  { key: "ignored", cls: "bg-fg/35" },
  { key: "open", cls: "bg-fg/12" },
];

// The same outcome colours as the bars above, for the SVG charts (theme tokens only).
const OUTCOME_SERIES: Series[] = [
  { key: "accepted", label: "Accepted", color: "var(--ok)" },
  { key: "fixed", label: "Fixed", color: "color-mix(in oklab, var(--ok) 60%, transparent)" },
  { key: "dismissed", label: "Dismissed", color: "var(--warn)" },
  { key: "rejected", label: "False positive", color: "var(--danger)" },
  { key: "ignored", label: "Ignored", color: "color-mix(in oklab, var(--fg) 35%, transparent)" },
  { key: "open", label: "Open", color: "color-mix(in oklab, var(--fg) 12%, transparent)" },
];

/** Decisions a person made (not "fixed" or "ignored", which Ido observes). */
const humanDecided = (c: AcceptanceCounts) => c.accepted + c.dismissed + c.rejected;

const AGENT_LABEL: Record<string, string> = {
  security: "Security agent",
  logic: "Logic agent",
  quality: "Quality agent",
  semgrep: "Semgrep",
  codeql: "CodeQL",
};

function OutcomeBar({ c, label }: { c: AcceptanceCounts; label: string }) {
  if (c.posted === 0) return null;
  const parts = SEGMENTS.filter((s) => c[s.key] > 0);
  return (
    <div
      role="img"
      aria-label={`${label}: ${parts.map((s) => `${c[s.key]} ${OUTCOME_LABEL[s.key].toLowerCase()}`).join(", ")}.`}
      className="flex h-2 overflow-hidden rounded-full bg-fg/10"
    >
      {parts.map((s) => (
        <span key={s.key} className={`block h-full ${s.cls}`} style={{ width: `${(c[s.key] / c.posted) * 100}%` }} />
      ))}
    </div>
  );
}

function Legend() {
  return (
    <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg/80">
      {SEGMENTS.map((s) => (
        <li key={s.key} className="inline-flex items-center gap-1.5">
          <span aria-hidden className={`inline-block size-2.5 rounded-sm ${s.cls}`} />
          {OUTCOME_LABEL[s.key]}
        </li>
      ))}
    </ul>
  );
}

type Row = AcceptanceCounts & { label: string; mono?: boolean };

function Breakdown({ id, title, first, rows }: { id: string; title: string; first: string; rows: Row[] }) {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby={id} className="mt-10">
      <h2 id={id} className="eyebrow mb-3">
        {title}
      </h2>
      <div className="card overflow-x-auto">
        <table className="w-full min-w-[40rem] text-left text-sm">
          <thead className="text-xs text-fg/80">
            <tr>
              <th className="px-4 py-3 font-normal">{first}</th>
              <th className="px-4 py-3 text-right font-normal">Posted</th>
              <th className="px-4 py-3 text-right font-normal">Accepted + fixed</th>
              <th className="px-4 py-3 text-right font-normal">Dismissed + false positive</th>
              <th className="px-4 py-3 text-right font-normal">Ignored</th>
              <th className="px-4 py-3 text-right font-normal">Open</th>
              <th className="px-4 py-3 text-right font-normal">Acceptance</th>
              <th className="w-32 px-4 py-3 font-normal">
                <span className="sr-only">Outcome mix</span>
              </th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {rows.map((r) => (
              <tr key={r.label} className="border-t border-fg/10">
                <td className={`px-4 py-3 text-fg ${r.mono ? "font-mono text-[13px]" : ""}`}>{r.label}</td>
                <td className="px-4 py-3 text-right">{r.posted}</td>
                <td className="px-4 py-3 text-right">{r.accepted + r.fixed}</td>
                <td className="px-4 py-3 text-right">{r.dismissed + r.rejected}</td>
                <td className="px-4 py-3 text-right">{r.ignored}</td>
                <td className="px-4 py-3 text-right">{r.open}</td>
                <td className="px-4 py-3 text-right text-fg">{pct(r.acceptanceRate)}</td>
                <td className="px-4 py-3">
                  <OutcomeBar c={r} label={r.label} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** Why a rate reads 0% or n/a, and what fills it. Shown whenever nobody has accepted anything yet. */
function Explain({ a }: { a: AcceptanceData }) {
  const t = a.totals;
  const human = humanDecided(t);
  if (t.accepted + t.fixed > 0 && human > 0) return null;
  return (
    <div className="mt-6">
      <Note icon={HelpCircle} title="Why these rates read the way they do">
        <ul className="list-disc space-y-1 pl-5">
          {t.decided > 0 && t.accepted + t.fixed === 0 && (
            <li>
              Acceptance is 0% because, of the {t.decided} findings that are no longer open, {t.ignored} were left
              unanswered when their pull request merged or closed (counted as <b>ignored</b>), and none has been
              accepted by a reviewer or fixed by a later push yet.
            </li>
          )}
          {t.decided === 0 && <li>Acceptance is n/a because every posted finding is still open.</li>}
          {human === 0 && (
            <li>
              Dismissal rate is n/a because no reviewer has decided any finding yet. It is not 0%: nobody has been
              asked.
            </li>
          )}
          {t.open > 0 && <li>{t.open} findings are still open and are not counted in either rate until decided.</li>}
        </ul>
        <p className="mt-2 font-medium text-fg">What fills these numbers</p>
        <ul className="mt-1 list-disc space-y-1 pl-5">
          <li>
            A reviewer presses <b>Resolve</b>, <b>Dismiss</b> or <b>False positive</b> on a finding in the{" "}
            <a className="link" href={href("/findings")}>
              findings
            </a>{" "}
            or pull request view.
          </li>
          <li>
            Or replies on the pull request: <code>/ido resolve F-XXXXX reason</code>,{" "}
            <code>/ido dismiss F-XXXXX reason</code> or <code>/ido false-positive F-XXXXX reason</code>.
          </li>
          <li>
            <b>Fixed</b> is counted automatically when a later push changes the flagged code and the new review no
            longer reports it.
          </li>
        </ul>
      </Note>
    </div>
  );
}

function PullRequests({ rows }: { rows: NonNullable<AcceptanceData["pullRequests"]> }) {
  return (
    <section aria-labelledby="by-pr" className="mt-10">
      <h2 id="by-pr" className="eyebrow mb-1">
        The pull requests behind the numbers
      </h2>
      <p className="mb-3 text-sm text-fg/80">Most posted findings first. Open one to decide on its findings.</p>
      <div className="card overflow-x-auto">
        <table className="w-full min-w-[40rem] text-left text-sm">
          <thead className="text-xs text-fg/80">
            <tr>
              <th className="px-4 py-3 font-normal">Pull request</th>
              <th className="px-4 py-3 text-right font-normal">Posted</th>
              <th className="px-4 py-3 text-right font-normal">Accepted + fixed</th>
              <th className="px-4 py-3 text-right font-normal">Turned down</th>
              <th className="px-4 py-3 text-right font-normal">Ignored</th>
              <th className="px-4 py-3 text-right font-normal">Open</th>
              <th className="w-32 px-4 py-3 font-normal">
                <span className="sr-only">Outcome mix</span>
              </th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {rows.map((r) => (
              <tr key={r.pullRequestId} className="border-t border-fg/10">
                <td className="max-w-[22rem] px-4 py-3">
                  <a className="link block truncate" href={href(`/pulls/${r.pullRequestId}`)} title={r.title}>
                    {r.title}
                  </a>
                  <span className="block truncate font-mono text-xs text-fg/80">
                    {r.repository}#{r.number}
                  </span>
                </td>
                <td className="px-4 py-3 text-right">{r.posted}</td>
                <td className="px-4 py-3 text-right">{r.accepted + r.fixed}</td>
                <td className="px-4 py-3 text-right">{r.dismissed + r.rejected}</td>
                <td className="px-4 py-3 text-right">{r.ignored}</td>
                <td className="px-4 py-3 text-right">{r.open}</td>
                <td className="px-4 py-3">
                  <OutcomeBar c={r} label={`${r.repository}#${r.number}`} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Recent({ rows }: { rows: AcceptanceData["recent"] }) {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="recent" className="mt-10">
      <h2 id="recent" className="eyebrow mb-1">
        Latest outcomes
      </h2>
      <p className="mb-3 text-sm text-fg/80">
        With the reviewer's reason for a human decision, and what Ido saw for "fixed" and "ignored".
      </p>
      <ul className="card divide-y divide-fg/10">
        {rows.map((r) => (
          <li key={`${r.findingKey}-${r.atUtc}`} className="flex flex-col gap-1 p-4 text-sm sm:flex-row sm:gap-4">
            <span className="w-28 shrink-0 font-medium text-fg">{OUTCOME_LABEL[r.outcome]}</span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-fg" title={r.title}>
                {r.title}
              </span>
              <span className="block text-xs text-fg/80">
                <span className="font-mono">{r.findingKey}</span> · {r.repository} #{r.pullRequestNumber} ·{" "}
                {r.severity} {r.category}
              </span>
              {r.reason && (
                <span className="mt-1 block break-words text-fg/85">
                  “{r.reason}”{" "}
                  <span className="text-xs text-fg/80">({r.decidedBy === "ido" ? "observed by Ido" : r.decidedBy})</span>
                </span>
              )}
            </span>
            <time dateTime={r.atUtc} className="shrink-0 text-xs text-fg/80">
              {r.atUtc.slice(0, 10)}
            </time>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function Acceptance() {
  const [days, setDays] = useState<number>(30);
  const acc = useAsync(() => api.acceptance(days), [days]);
  const a = acc.data;

  return (
    <>
      <PageHeader
        eyebrow="Signal, not noise"
        title="Acceptance"
        description="What happened to the comments Ido posted: accepted or fixed by the developer, dismissed or marked a false positive with a reason, or left unanswered when the pull request closed."
      >
        <PeriodPicker days={days} onChange={setDays} />
      </PageHeader>

      {acc.error ? (
        <ErrorState error={acc.error} onRetry={acc.reload} />
      ) : !a ? (
        <Loading label="Loading acceptance" />
      ) : (
        <div aria-busy={acc.loading} className={`transition-opacity ${acc.loading ? "opacity-60" : ""}`}>
          {acc.loading && (
            <p role="status" className="mb-3 text-sm text-fg/80">
              Updating to the last {days} days…
            </p>
          )}

          <p className="mb-4 text-sm text-fg/80">
            Findings posted from <b className="text-fg">{a.windowStartUtc.slice(0, 10)}</b> to today (
            {a.generatedAtUtc.slice(0, 10)}), UTC.
            {a.firstPostedAt && a.firstPostedAt.slice(0, 10) > a.windowStartUtc.slice(0, 10)
              ? ` Ido posted its first finding on ${longDay(a.firstPostedAt)}, so a longer period shows the same numbers.`
              : ""}
          </p>

          {a.scope === "repositories" && (
            <div className="mb-6">
              <Note icon={Lock} title="Showing your repositories only">
                Your key is limited to some repositories, so this page counts only the findings posted on them.
              </Note>
            </div>
          )}

          {a.totals.posted === 0 ? (
            <Empty title={`No findings posted in the last ${a.days} days`} icon={CheckCheck}>
              Every comment Ido posts on a pull request is followed here: resolved or dismissed in the{" "}
              <a className="underline" href={href("/pulls")}>
                pull request view
              </a>{" "}
              or with an <code>/ido</code> command, fixed by a later push, or left open when the pull request closes.
            </Empty>
          ) : (
            <>
              <dl className="rise grid grid-cols-2 gap-3 lg:grid-cols-5">
                <Stat
                  label="Acceptance rate"
                  value={pct(a.totals.acceptanceRate)}
                  hint={
                    a.totals.decided
                      ? `${a.totals.accepted + a.totals.fixed} of ${a.totals.decided} decided findings`
                      : "Nothing decided yet"
                  }
                />
                <Stat
                  label="Dismissal rate"
                  value={
                    humanDecided(a.totals)
                      ? pct((a.totals.dismissed + a.totals.rejected) / humanDecided(a.totals))
                      : "n/a"
                  }
                  hint={
                    humanDecided(a.totals)
                      ? `${a.totals.dismissed + a.totals.rejected} of ${humanDecided(a.totals)} reviewer decisions`
                      : "No reviewer has decided a finding yet"
                  }
                />
                <Stat
                  label={`Posted, last ${a.days} days`}
                  value={a.totals.posted}
                  hint={`${a.totals.open} still open`}
                />
                <Stat
                  label="Fixed by a later push"
                  value={a.totals.fixed}
                  hint={`${a.totals.accepted} more marked resolved by a reviewer`}
                />
                <Stat
                  label="Turned down"
                  value={a.totals.dismissed + a.totals.rejected}
                  hint={`${a.totals.rejected} false positive · ${a.totals.ignored} ignored at merge or close`}
                />
              </dl>

              <Explain a={a} />

              <div className="card mt-6 p-4">
                <OutcomeBar c={a.totals} label="All posted findings" />
                <Legend />
              </div>

              {a.daily && a.daily.some((d) => d.posted > 0) && (
                <ChartCard
                  id="per-day"
                  className="mt-10"
                  title="Outcomes by the day the finding was posted"
                  explain="Each bar is the findings Ido posted that day, coloured by what has happened to them since."
                >
                  <Columns
                    data={everyDay(a.windowStartUtc, a.days, a.daily).map((d) => ({
                      label: d.date,
                      values: Object.fromEntries(OUTCOME_SERIES.map((o) => [o.key, d[o.key as keyof AcceptanceCounts] as number])),
                    }))}
                    series={OUTCOME_SERIES}
                    summary={`Findings posted per day over ${a.days} days, by outcome: ${a.totals.posted} posted, ${
                      a.totals.accepted + a.totals.fixed
                    } accepted or fixed, ${a.totals.ignored} ignored, ${a.totals.open} open.`}
                  />
                </ChartCard>
              )}

              <Breakdown
                id="by-repo"
                title="By repository"
                first="Repository"
                rows={a.byRepository.map((r) => ({ ...r, label: r.fullName, mono: true }))}
              />
              <Breakdown
                id="by-severity"
                title="By severity"
                first="Severity"
                rows={a.bySeverity.map((r) => ({ ...r, label: r.severity }))}
              />
              {a.pullRequests && a.pullRequests.length > 0 && <PullRequests rows={a.pullRequests} />}
              <Breakdown
                id="by-agent"
                title="By agent or tool"
                first="Agent"
                rows={a.byAgent.map((r) => ({ ...r, label: AGENT_LABEL[r.agent] ?? r.agent }))}
              />
              <Breakdown
                id="by-category"
                title="By category"
                first="Category"
                rows={a.byCategory.map((r) => ({ ...r, label: r.category }))}
              />
              <Recent rows={a.recent} />
            </>
          )}
          <details className="mt-8 text-xs text-fg/80">
            <summary className="cursor-pointer">How each outcome is decided</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              <li>
                <b>Accepted</b>, <b>dismissed</b>, <b>false positive</b>: a reviewer's decision, with its reason. A
                human decision always wins.
              </li>
              <li>
                <b>Fixed</b>: a later push changed the flagged code (read at that exact commit, so force pushes count
                what is really there), its review ran in full and did not report the finding again. Moved code,
                reformatting and new comments are not a fix; code that comes back turns the finding open again.
              </li>
              <li>
                <b>Ignored</b>: the pull request was merged or closed with the finding still open and no decision.
              </li>
              <li>
                Acceptance rate = (accepted + fixed) ÷ everything that is no longer open. Findings posted from{" "}
                {a.windowStartUtc} (UTC). No model calls are made to track any of this.
              </li>
            </ul>
          </details>
        </div>
      )}
    </>
  );
}

/** The API lists only the days with posted findings; fill the rest of the period with empty
 * days so the time axis is true (gaps show as gaps). */
export function everyDay(
  windowStartUtc: string,
  days: number,
  daily: (AcceptanceCounts & { date: string })[],
): (AcceptanceCounts & { date: string })[] {
  const byDate = new Map(daily.map((d) => [d.date.slice(0, 10), d]));
  const start = Date.UTC(
    Number(windowStartUtc.slice(0, 4)),
    Number(windowStartUtc.slice(5, 7)) - 1,
    Number(windowStartUtc.slice(8, 10)),
  );
  const empty: AcceptanceCounts = {
    posted: 0, open: 0, fixed: 0, accepted: 0, dismissed: 0, rejected: 0, ignored: 0,
    decided: 0, acceptanceRate: null, dismissalRate: null,
  };
  const out: (AcceptanceCounts & { date: string })[] = [];
  for (let i = 0; i < days; i++) {
    const date = new Date(start + i * 86_400_000).toISOString().slice(0, 10);
    out.push(byDate.get(date) ?? { ...empty, date });
  }
  return out;
}
