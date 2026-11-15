import { useState } from "react";
import { Download, GraduationCap, Lock, TrendingDown, TrendingUp, Minus } from "lucide-react";
import { ApiError, api, downloadTeachingCsv } from "../api";
import { Empty, ErrorState, Loading, Note, PageHeader, Stat } from "../components/ui";
import { href, navigate, useAsync, useRoute } from "../lib";
import type { TeachingOverview, TeachingStudent } from "../types";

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
        title="Students"
        description={
          <>
            For each student: the concepts Ido flagged in their pull requests, the ones that came back in more than one
            pull request, and whether they act on the comments more over time. Every concept links to its page in the{" "}
            <a className="link" href={href("/concepts")}>
              concept glossary
            </a>
            .
          </>
        }
      >
        <div role="group" aria-label="Time window" className="flex gap-1">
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
        <ErrorState error={res.error} onRetry={res.reload} />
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
          {t.options.repositories.length === 0 ? (
            <Empty title="No repository is in teaching mode yet" icon={GraduationCap}>
              Add <code>mode: teaching</code> to the repository's <code>.ido.yml</code> (or to your organisation's{" "}
              <code>.github</code> repository) and open a pull request. Repositories appear here after their first
              review in teaching mode.
            </Empty>
          ) : (
            <>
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

                  <section aria-labelledby="students" className="mt-10">
                    <h2 id="students" className="eyebrow mb-3">
                      Students
                    </h2>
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
                      Concepts across the class
                    </h2>
                    <ul className="card divide-y divide-fg/10">
                      {t.concepts.map((c) => (
                        <li key={c.concept} className="flex flex-wrap items-center gap-x-4 gap-y-1 p-4 text-sm">
                          <a className="link min-w-0 flex-1" href={href(`/concepts/${c.concept}`)}>
                            {c.title}
                          </a>
                          <span className="tabular-nums text-fg/80">
                            {c.posted} findings · {c.students} students · {c.repeatStudents} repeated
                          </span>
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
