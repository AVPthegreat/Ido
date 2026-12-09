import { useState } from "react";
import { Download, GraduationCap, Lock, TrendingDown, TrendingUp, Minus } from "lucide-react";
import { ApiError, api, downloadTeachingCsv } from "../api";
import { Empty, ErrorState, Loading, Note, PageHeader, Stat } from "../components/ui";
import { ChartCard, Columns, MODE_COLOR, shortDay, type Series } from "../components/charts";
import { href, navigate, useAsync, useRoute } from "../lib";
import type { TeachingOverview, TeachingStudent } from "../types";

// Repeat vs first-time findings per week. Checked with the dataviz validator on the dark
// surface: CVD separation ΔE 28.6 and 3:1 contrast pass; first-time is the app's neutral
// "other" grey on purpose (it is the baseline), and a legend plus a table view carry identity.
const WEEK_SERIES: Series[] = [
  { key: "first", label: "First time for that student", color: MODE_COLOR.staticOnlyOther },
  { key: "repeats", label: "Repeat (same concept as an earlier PR)", color: "var(--violet)" },
];

const WINDOWS = [30, 90, 365] as const;

function pct(v: number | null | undefined): string {
  return v === null || v === undefined ? "n/a" : `${Math.round(v * 100)}%`;
}

const TREND: Record<string, { label: string; icon: typeof TrendingUp; cls: string }> = {
  improving: { label: "Improving", icon: TrendingUp, cls: "text-ok" },
  steady: { label: "Steady", icon: Minus, cls: "text-fg/80" },
  slipping: { label: "Slipping", icon: TrendingDown, cls: "text-warn" },
};

function Trend({ s }: { s: TeachingStudent }) {
  if (!s.trend) return <span className="text-fg/80">Too early</span>;
  const t = TREND[s.trend];
  const Icon = t.icon;
  return (
    <span
      className={`inline-flex items-center gap-1 ${t.cls}`}
      title={`Acted on ${pct(s.firstHalf.actedRate)} of decided findings in the first half of the window, ${pct(s.secondHalf.actedRate)} in the second.`}
    >
      <Icon aria-hidden size={14} />
      {t.label}
    </span>
  );
}

function ConceptChip({ id, title, repeat }: { id: string; title: string; repeat?: boolean }) {
  return (
    <a
      href={href(`/concepts/${id}`)}
      className={`badge ${repeat ? "border-warn/50 text-fg" : ""}`}
      title={repeat ? "Flagged in more than one pull request" : undefined}
    >
      {title}
      {repeat && <span className="sr-only"> (repeat)</span>}
    </a>
  );
}

function StudentRow({ s }: { s: TeachingStudent }) {
  const [open, setOpen] = useState(false);
  const repeats = s.concepts.filter((c) => c.repeat);
  return (
    <>
      <tr className="border-t border-fg/10 align-top">
        <td className="px-4 py-3">
          <button
            type="button"
            className="link font-mono text-[13px]"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
          >
            {s.login}
          </button>
          {s.batches.length > 0 && <span className="block text-xs text-fg/80">{s.batches.join(", ")}</span>}
        </td>
        <td className="px-4 py-3 text-right tabular-nums">{s.pullRequests}</td>
        <td className="px-4 py-3 text-right tabular-nums">{s.posted}</td>
        <td className="px-4 py-3 text-right tabular-nums">{pct(s.actedRate)}</td>
        <td className="px-4 py-3">
          {repeats.length === 0 ? (
            <span className="text-fg/80">None</span>
          ) : (
            <span className="flex flex-wrap gap-1">
              {repeats.map((c) => (
                <ConceptChip key={c.concept} id={c.concept} title={c.title} repeat />
              ))}
            </span>
          )}
        </td>
        <td className="px-4 py-3">
          <Trend s={s} />
        </td>
      </tr>
      {open && (
        <tr className="bg-fg/[0.02]">
          <td colSpan={6} className="px-4 pb-4 pt-1">
            <p className="mb-2 text-xs text-fg/80">
              Repositories: <span className="font-mono">{s.repositories.join(", ")}</span>. Findings per pull request:{" "}
              {s.firstHalf.findingsPerPr ?? "n/a"} in the first half of the window, {s.secondHalf.findingsPerPr ?? "n/a"}{" "}
              in the second.
            </p>
            <table className="w-full min-w-[32rem] text-left text-sm">
              <caption className="sr-only">Concepts flagged for {s.login}</caption>
              <thead className="text-xs text-fg/80">
                <tr>
                  <th className="py-1 font-normal">Concept</th>
                  <th className="py-1 text-right font-normal">Flagged</th>
                  <th className="py-1 text-right font-normal">Pull requests</th>
                  <th className="py-1 text-right font-normal">Fixed or resolved</th>
                  <th className="py-1 text-right font-normal">Dismissed</th>
                  <th className="py-1 text-right font-normal">Ignored</th>
                  <th className="py-1 text-right font-normal">Open</th>
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {s.concepts.map((c) => (
                  <tr key={c.concept} className="border-t border-fg/10">
                    <td className="py-1.5">
                      <a className="link" href={href(`/concepts/${c.concept}`)}>
                        {c.title}
                      </a>
                      {c.repeat && <span className="ml-2 text-xs text-warn">repeat</span>}
                    </td>
                    <td className="py-1.5 text-right">{c.posted}</td>
                    <td className="py-1.5 text-right">{c.pullRequests}</td>
                    <td className="py-1.5 text-right">{c.fixed + c.accepted}</td>
                    <td className="py-1.5 text-right">{c.dismissed + c.rejected}</td>
                    <td className="py-1.5 text-right">{c.ignored}</td>
                    <td className="py-1.5 text-right">{c.open}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </td>
        </tr>
      )}
    </>
  );
}

/** The concepts most students keep getting wrong, with who repeats them. */
/** " +N more" after a capped login list (the API lists at most 50 per concept) */
export function moreText(n: number | undefined): string {
  return n && n > 0 ? ` +${n} more` : "";
}

function TopRepeats({ t }: { t: TeachingOverview }) {
  const self = t.scope === "self";
  return (
    <section aria-labelledby="top-repeats" className="mt-10">
      <h2 id="top-repeats" className="eyebrow mb-1">
        {self ? "Your repeated mistakes" : "Top repeated mistakes"}
      </h2>
      <p className="mb-3 text-sm text-fg/80">
        A concept counts as repeated when Ido flagged it in two or more of the same student's pull requests.
      </p>
      {t.topRepeats.length === 0 ? (
        <p className="card p-4 text-sm text-fg/80">
          No repeated mistakes in this period: no concept was flagged twice for the same student.
        </p>
      ) : (
        <ol className="card divide-y divide-fg/10">
          {t.topRepeats.map((r, i) => (
            <li key={r.concept} className="flex flex-col gap-1 p-4 text-sm sm:flex-row sm:items-baseline sm:gap-4">
              <span className="w-6 shrink-0 tabular-nums text-fg/80" aria-hidden>
                {i + 1}.
              </span>
              <div className="min-w-0 flex-1">
                <a className="link font-medium" href={href(`/concepts/${r.concept}`)}>
                  {r.title}
                </a>
                <p className="mt-0.5 break-words text-xs text-fg/80">
                  {self ? (
                    "Flagged again in a later pull request."
                  ) : (
                    <>
                      Repeated by: <span className="font-mono">{r.logins.join(", ")}</span>
                      {moreText(r.moreLogins)}
                    </>
                  )}
                </p>
              </div>
              <span className="tabular-nums text-fg/80">
                {self
                  ? `${r.posted} findings`
                  : `${r.repeatStudents} of ${r.students} ${r.students === 1 ? "student" : "students"} · ${r.posted} findings`}
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

/** Findings per UTC week, split into first-time and repeat. */
function OverTime({ t }: { t: TeachingOverview }) {
  const weeks = t.timeline;
  const total = weeks.reduce((a, w) => a + w.posted, 0);
  const repeats = weeks.reduce((a, w) => a + w.repeats, 0);
  const busiest = weeks.reduce<(typeof weeks)[number] | null>((b, w) => (!b || w.posted > b.posted ? w : b), null);
  const span = `${weeks.length} ${weeks.length === 1 ? "week" : "weeks"}`;
  const summary =
    total === 0
      ? `No findings in the ${span} shown.`
      : `${total} findings over ${span}, ${repeats} of them repeats. Busiest week: ${shortDay(
          busiest?.weekStartUtc ?? "",
        )} with ${busiest?.posted ?? 0}.`;
  return (
    <ChartCard
      id="over-time"
      title="Over time"
      className="mt-10"
      explain="Findings Ido posted each week (weeks start on Monday, UTC). Fewer repeats over time means the comments are being learned from."
    >
      <Columns
        data={weeks.map((w) => ({
          label: w.weekStartUtc,
          values: { first: Math.max(0, w.posted - w.repeats), repeats: w.repeats },
        }))}
        series={WEEK_SERIES}
        summary={summary}
        firstColumn="Week of"
      />
      {busiest && busiest.posted > 0 && busiest.topConcepts.length > 0 && (
        <p className="mt-2 text-xs text-fg/80">
          Most flagged in the week of {shortDay(busiest.weekStartUtc)}:{" "}
          {busiest.topConcepts.map((c) => c.title).join(", ")}.
        </p>
      )}
    </ChartCard>
  );
}

function Filters({ t, q }: { t: TeachingOverview; q: Record<string, string> }) {
  const go = (patch: Record<string, string>) => navigate("/teaching", { ...q, ...patch });
  return (
    <div className="mb-6 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
      {t.options.installations.length > 1 && (
        <>
          <label htmlFor="t-inst" className="sr-only">
            Installation
          </label>
          <select id="t-inst" className="input sm:w-56" value={q.installationId ?? ""} onChange={(e) => go({ installationId: e.target.value })}>
            <option value="">All installations</option>
            {t.options.installations.map((i) => (
              <option key={i.id} value={i.id}>
                {i.account}
              </option>
            ))}
          </select>
        </>
      )}
      <label htmlFor="t-repo" className="sr-only">
        Repository
      </label>
      <select id="t-repo" className="input sm:w-64" value={q.repository ?? ""} onChange={(e) => go({ repository: e.target.value })}>
        <option value="">All teaching repositories</option>
        {t.options.repositories.map((r) => (
          <option key={r} value={r}>
            {r}
          </option>
        ))}
      </select>
      <label htmlFor="t-batch" className="sr-only">
        Batch
      </label>
      <select id="t-batch" className="input sm:w-48" value={q.batch ?? ""} onChange={(e) => go({ batch: e.target.value })}>
        <option value="">All batches</option>
        {t.options.batches.map((b) => (
          <option key={b} value={b}>
            {b}
          </option>
        ))}
      </select>
    </div>
  );
}

// The organisation-level file from docs/teaching.md (keys parsed by src/ido/teaching/config.py).
const TEACHING_YML = `# In the organisation's .github repository: .github/.ido.yml
# (or in one repository's own .ido.yml, on its default branch)
mode: teaching                 # review (default) | teaching
level: beginner                # beginner | intermediate (default) | advanced
reveal_fix_after: never        # or hours, e.g. 72: then students may ask /ido fix
instructors: ["id:4825513", prof-rao]   # GitHub account ids (safest) or logins
batch: cse-2026-a              # optional: this repository's class or section`;

/**
 * A tutor comment, laid out exactly as src/ido/teaching/comments.py (format_teaching_comment)
 * builds it. The concept name, summary and question are the real "sql-injection" entry of
 * src/ido/teaching/concepts.json; the title and "why this matters" text are written by the
 * AI for each finding, so their wording here is only an example.
 */
function ExampleComment() {
  return (
    <figure className="card overflow-hidden">
      <figcaption className="border-b border-fg/10 px-4 py-2.5 text-xs text-fg/80">
        Example: a comment Ido posts on a student's pull request, on line 14 of <code>app/users.py</code>
      </figcaption>
      <div className="space-y-3 px-4 py-4 text-sm leading-relaxed text-fg/90">
        <p>
          <b>HIGH · security</b> — The search query is built by joining the user's text into the SQL string
        </p>
        <p>
          <b>Concept: SQL injection.</b> User input pasted into a SQL string can change what the query does.{" "}
          <a className="link" href={href("/concepts/sql-injection")}>
            Learn more
          </a>
        </p>
        <div>
          <p className="font-semibold">Why this matters</p>
          <p className="text-fg/85">
            The name typed into the search box goes straight into the query. Someone could type a quote and add
            their own SQL, and read other people's rows.
          </p>
        </div>
        <blockquote className="border-l-2 border-fg/25 pl-3">
          <p className="font-semibold">Where</p>
          <code className="text-[13px]">cur.execute("SELECT * FROM users WHERE name = '" + name + "'")</code>
        </blockquote>
        <p>
          <b>Think about it</b>: Where does each value in this query come from, and could a user put a quote character
          in it?
        </p>
        <p className="italic text-fg/80">
          Teaching mode: Ido explains and hints; it does not write the fix. Only your instructor can ask Ido for the
          full fix (<code>/ido fix</code>).
        </p>
      </div>
    </figure>
  );
}

function ExplainerBody() {
  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <div className="space-y-5 text-sm leading-relaxed text-fg/85">
        <div>
          <h3 className="font-medium text-fg">What it is</h3>
          <p className="mt-1">
            For colleges and courses. Ido reviews student pull requests like a tutor, not a fixer. It finds the same
            real problems as in normal review mode, but each comment names the concept behind the problem (for example
            "SQL injection"), explains why it matters, links a short page in the{" "}
            <a className="link" href={href("/concepts")}>
              concept glossary
            </a>{" "}
            and ends with a hint or a question. It never writes the corrected code: a checker removes any code block
            from the comment.
          </p>
        </div>
        <div>
          <h3 className="font-medium text-fg">Who it is for</h3>
          <p className="mt-1">
            Faculty and teaching assistants, who see the whole class here; and students, who learn from the comments on
            GitHub and can see their own progress.
          </p>
        </div>
        <div>
          <h3 className="font-medium text-fg">How to switch it on</h3>
          <ol className="mt-1 list-decimal space-y-1 pl-5">
            <li>
              Install the Ido GitHub App on the class organisation, including its <code>.github</code> repository.
            </li>
            <li>
              Add the file below to the organisation's <code>.github</code> repository. Students cannot edit it, so they
              cannot switch teaching mode off. (A single repository's own <code>.ido.yml</code> works too, but a student
              with write access could change it.)
            </li>
            <li>Open a pull request. The repository appears here after its first review in teaching mode.</li>
          </ol>
          <pre className="code mt-2" aria-label="Example teaching configuration">
            {TEACHING_YML}
          </pre>
          <p className="mt-1 text-xs text-fg/80">
            All keys:{" "}
            <a className="link" href={href("/configuration")}>
              Configuration
            </a>
            .
          </p>
        </div>
      </div>
      <div className="space-y-5 text-sm leading-relaxed text-fg/85">
        <ExampleComment />
        <div>
          <h3 className="font-medium text-fg">What this page shows once it is on</h3>
          <ul className="mt-1 list-disc space-y-1 pl-5">
            <li>Every student (pull request author), with their pull requests and the comments Ido posted.</li>
            <li>
              <b>Acted on</b>: the share of comments the student fixed or resolved.
            </li>
            <li>
              <b>Repeat mistakes</b>: the same concept flagged in two or more of their pull requests.
            </li>
            <li>
              <b>Trend</b>: improving, steady or slipping, comparing the first and second half of the period.
            </li>
            <li>The concepts across the whole class, filters by repository and batch, and a CSV export.</li>
          </ul>
        </div>
        <div>
          <h3 className="font-medium text-fg">The 30 / 90 / 365 days buttons</h3>
          <p className="mt-1">
            They choose the period of student activity shown: only Ido's reviews (and the comments in them) from the
            last 30, 90 or 365 days count. The trend compares the first half of that period with the second half.
          </p>
        </div>
      </div>
    </div>
  );
}

/** Always visible: open when there is nothing to show yet, folded away once there is data. */
function TeachingExplainer({ hasData }: { hasData: boolean }) {
  if (!hasData)
    return (
      <section aria-labelledby="teach-what" className="card rise mb-8 p-5 sm:p-6">
        <h2 id="teach-what" className="eyebrow mb-4">
          What teaching mode is
        </h2>
        <ExplainerBody />
      </section>
    );
  return (
    <details className="card mb-8 p-5">
      <summary className="cursor-pointer text-sm font-medium text-fg">What teaching mode is, and how to read this page</summary>
      <div className="mt-4">
        <ExplainerBody />
      </div>
    </details>
  );
}

/** Faculty view: per student, the concepts Ido flagged, repeat mistakes and whether they improve. */
export function Teaching() {
  const route = useRoute();
  const q: Record<string, string> = {};
  for (const k of ["days", "installationId", "repository", "batch"]) {
    const v = route.query.get(k);
    if (v) q[k] = v;
  }
  const days = Number(q.days) || 90;
  const query = { days, installationId: q.installationId, repository: q.repository, batch: q.batch };
  const res = useAsync(() => api.teaching(query), [days, q.installationId, q.repository, q.batch]);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const t = res.data;

  const exportCsv = async () => {
    setExportError(null);
    setExporting(true);
    try {
      await downloadTeachingCsv(query);
    } catch (e) {
      setExportError(e instanceof ApiError ? e.message : "The export failed.");
    } finally {
      setExporting(false);
    }
  };

  return (
    <>
      <PageHeader
        eyebrow="Teaching mode"
        title={t?.scope === "self" ? "Your progress" : "Class insights"}
        description={
          t?.scope === "self" ? (
            <>
              The concepts Ido flagged on your own pull requests, the ones you repeated, and whether you act on the
              comments more over time.
            </>
          ) : (
            <>
              In teaching mode Ido comments on student pull requests like a tutor. This page shows the class's top
              repeated mistakes, each student's weak concepts, and whether they act on the comments more over time.
            </>
          )
        }
      >
        <div role="group" aria-label="Time window" className="flex items-center gap-1">
          <span className="mr-1 text-xs text-fg/80" title="Only reviews from this many recent days count">
            Period shown:
          </span>
          {WINDOWS.map((w) => (
            <button
              key={w}
              type="button"
              aria-pressed={days === w}
              className={days === w ? "btn-secondary" : "btn-ghost"}
              onClick={() => navigate("/teaching", { ...q, days: w })}
            >
              {w} days
            </button>
          ))}
        </div>
        <button type="button" className="btn-secondary" onClick={exportCsv} disabled={exporting || !t}>
          <Download aria-hidden size={15} /> {exporting ? "Exporting…" : "Export CSV"}
        </button>
      </PageHeader>
      {exportError && (
        <p role="alert" className="mb-4 text-sm text-danger">
          {exportError}
        </p>
      )}

      {res.error ? (
        <>
          <ErrorState error={res.error} onRetry={res.reload} />
          <TeachingExplainer hasData={false} />
        </>
      ) : !t ? (
        <Loading label="Loading students" />
      ) : (
        <div aria-busy={res.loading} className={`transition-opacity ${res.loading ? "opacity-60" : ""}`}>
          {t.scope === "self" && (
            <div className="mb-6">
              <Note icon={Lock} title="Showing your own pull requests">
                Your key can read but not review, so this page shows only the pull requests you opened. Your
                instructor sees the whole class.
              </Note>
            </div>
          )}
          <TeachingExplainer hasData={t.options.repositories.length > 0} />
          {t.options.repositories.length === 0 ? (
            t.scope === "self" ? (
              <Empty title="None of your pull requests has been reviewed in teaching mode yet" icon={GraduationCap}>
                Open a pull request in a class repository. Ido's comments appear on GitHub, and your progress appears
                here.
              </Empty>
            ) : (
              <Empty title="No repository is in teaching mode yet" icon={GraduationCap}>
                Follow the three steps above. A repository appears here after its first review in teaching mode.
              </Empty>
            )
          ) : (
            <>
              <p className="mb-3 text-sm text-fg/80">
                Showing student activity from the last {t.days} days (since {t.windowStartUtc}).
              </p>
              <Filters t={t} q={q} />
              {t.students.length === 0 ? (
                <Empty title={`No findings posted in the last ${t.days} days`} icon={GraduationCap}>
                  Nothing matches these filters yet.
                </Empty>
              ) : (
                <>
                  <dl className="rise grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                    <Stat label="Students" value={t.students.length} hint={`${t.repositories.length} repositories`} />
                    <Stat
                      label="With a repeat mistake"
                      value={t.students.filter((s) => s.repeatConcepts.length > 0).length}
                      hint="Same concept in two or more pull requests"
                    />
                    <Stat
                      label="Improving"
                      value={t.students.filter((s) => s.trend === "improving").length}
                      hint={`${t.students.filter((s) => s.trend === "slipping").length} slipping`}
                    />
                    <Stat
                      label="Most flagged concept"
                      value={t.concepts[0]?.title ?? "n/a"}
                      hint={t.concepts[0] ? `${t.concepts[0].students} students` : undefined}
                    />
                  </dl>

                  <TopRepeats t={t} />
                  <OverTime t={t} />

                  <section aria-labelledby="students" className="mt-10">
                    <h2 id="students" className="eyebrow mb-1">
                      Per student
                    </h2>
                    <p className="mb-3 text-sm text-fg/80">Select a student to see every concept they were flagged for.</p>
                    <div className="card overflow-x-auto">
                      <table className="w-full min-w-[44rem] text-left text-sm">
                        <thead className="text-xs text-fg/80">
                          <tr>
                            <th className="px-4 py-3 font-normal">Student</th>
                            <th className="px-4 py-3 text-right font-normal">Pull requests</th>
                            <th className="px-4 py-3 text-right font-normal">Findings</th>
                            <th className="px-4 py-3 text-right font-normal">Acted on</th>
                            <th className="px-4 py-3 font-normal">Repeat mistakes</th>
                            <th className="px-4 py-3 font-normal">Trend</th>
                          </tr>
                        </thead>
                        <tbody>
                          {t.students.map((s) => (
                            <StudentRow key={s.login} s={s} />
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>

                  <section aria-labelledby="concepts" className="mt-10">
                    <h2 id="concepts" className="eyebrow mb-3">
                      Per concept, across the class
                    </h2>
                    <ul className="card divide-y divide-fg/10">
                      {t.concepts.map((c) => (
                        <li key={c.concept} className="flex flex-wrap items-center gap-x-4 gap-y-1 p-4 text-sm">
                          <a className="link min-w-0 flex-1" href={href(`/concepts/${c.concept}`)}>
                            {c.title}
                          </a>
                          <span className="tabular-nums text-fg/80">
                            {c.posted} findings · {c.students} {c.students === 1 ? "student" : "students"} ·{" "}
                            {c.repeatStudents} repeated
                          </span>
                          {t.scope !== "self" && c.repeatLogins.length > 0 && (
                            <span className="basis-full break-words text-xs text-fg/80">
                              Repeated by <span className="font-mono">{c.repeatLogins.join(", ")}</span>
                              {moreText(c.repeatLoginsMore)}
                            </span>
                          )}
                        </li>
                      ))}
                    </ul>
                  </section>
                </>
              )}
              <details className="mt-8 text-xs text-fg/80">
                <summary className="cursor-pointer">How these numbers are made</summary>
                <ul className="mt-2 list-disc space-y-1 pl-5">
                  <li>Only comments Ido posted on pull requests in teaching-mode repositories count.</li>
                  <li>
                    <b>Acted on</b>: fixed by a later push or marked resolved, out of the findings that are no longer
                    open. <b>Repeat</b>: the same concept flagged in two or more of the student's pull requests.
                  </li>
                  <li>
                    <b>Trend</b> compares the acted-on rate before and after {t.midpointUtc} (the middle of the window);
                    it needs at least two decided findings in each half.
                  </li>
                  <li>
                    Ido stores pull request metadata and its findings only, never grades. No model is called to make
                    this page.
                  </li>
                </ul>
              </details>
            </>
          )}
        </div>
      )}
    </>
  );
}
