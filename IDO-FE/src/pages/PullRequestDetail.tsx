import { useMemo, useState } from "react";
import { ArrowLeft, ExternalLink, HelpCircle, ListChecks, RefreshCw, SearchX, Sparkles } from "lucide-react";
import { api, ApiError } from "../api";
import { AuditList } from "../components/AuditList";
import { FindingCard } from "../components/FindingCard";
import { ResolveDialog } from "../components/ResolveDialog";
import { Empty, ErrorState, Loading, ReviewStateBadge, SeverityBadge, Term } from "../components/ui";
import { DECISIONS } from "../glossary";
import { formatDate, href, SEVERITIES, STATUS_LABELS, timeAgo, useAsync } from "../lib";
import { useSession } from "../session";
import type { Finding, FindingStatus, PullRequestDetail as PRDetail, ResolutionAction } from "../types";

type Tab = "findings" | "audit" | "jobs";
type GroupBy = "severity" | "source";

const STATUS_FILTERS: (FindingStatus | "ALL")[] = ["ALL", "OPEN", "RESOLVED", "DISMISSED", "FALSE_POSITIVE"];

const PIPELINE_LABEL: Record<string, string> = {
  single: "Single reviewer agent",
  multi: "Multi-agent",
  static: "Static analysis only",
};

function ReviewSummary({ p }: { p: PRDetail }) {
  const r = p.latestReview;
  if (!r)
    return (
      <div className="card p-5 text-sm text-white/70">
        <p className="eyebrow mb-1">Latest review</p>
        Not reviewed yet. Ido reviews a pull request when it is opened or updated
        {" "}(or when someone with reviewer rights presses Re-run review).
      </div>
    );
  return (
    <section aria-labelledby="review-summary" className="card p-5 sm:p-6">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 id="review-summary" className="eyebrow flex items-center gap-1.5">
          <Sparkles aria-hidden size={13} /> Latest review summary
        </h2>
        <span className="text-xs text-white/60">
          {PIPELINE_LABEL[r.pipeline] ?? r.pipeline} · commit <code>{r.commitSha.slice(0, 7)}</code> ·{" "}
          {r.createdAt ? timeAgo(r.createdAt) : "time unknown"}
          {r.commentId ? " · posted on GitHub" : ""}
        </span>
      </div>
      <p className="mt-3 max-h-56 overflow-y-auto whitespace-pre-wrap break-words text-[15px] leading-relaxed text-white/85">
        {r.summary || "No summary text was recorded for this review."}
      </p>
    </section>
  );
}

export function PullRequestDetail({ id }: { id: number }) {
  const { can } = useSession();
  const pr = useAsync(() => api.pullRequest(id), [id]);
  const [showRejected, setShowRejected] = useState(false);
  const findings = useAsync(() => api.findings(id, { includeRejected: showRejected }), [id, showRejected]);
  const [tab, setTab] = useState<Tab>("findings");
  const [groupBy, setGroupBy] = useState<GroupBy>("severity");
  const [status, setStatus] = useState<FindingStatus | "ALL">("ALL");
  const [dialog, setDialog] = useState<{ f: Finding; action: ResolutionAction } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [overrides, setOverrides] = useState<Record<number, Finding>>({});
  const [reanalyzing, setReanalyzing] = useState(false);

  const list = useMemo(
    () => (findings.data?.data ?? []).map((f) => overrides[f.id] ?? f),
    [findings.data, overrides],
  );
  const visible = list.filter((f) => status === "ALL" || (f.gateStatus !== "rejected" && f.status === status));

  const groups = useMemo(() => {
    const m = new Map<string, Finding[]>();
    const keyOf = (f: Finding) =>
      groupBy === "severity" ? f.severity : `${f.source.kind === "tool" ? "Static tool" : "Agent"}: ${f.source.name}`;
    const order = groupBy === "severity" ? [...SEVERITIES] : [];
    for (const k of order) m.set(k, []);
    for (const f of visible) {
      const k = keyOf(f);
      if (!m.has(k)) m.set(k, []);
      m.get(k)!.push(f);
    }
    return [...m.entries()].filter(([, v]) => v.length > 0);
  }, [visible, groupBy]);

  if (pr.loading && !pr.data) return <Loading label="Loading pull request" />;
  if (pr.error)
    return (
      <>
        <a className="btn-ghost -ml-3 mb-4" href={href("/pulls")}>
          <ArrowLeft aria-hidden size={14} /> Pull requests
        </a>
        <ErrorState error={pr.error} onRetry={pr.reload} />
      </>
    );
  if (!pr.data) return null;
  const p = pr.data;
  const counts = p.findingCounts;

  async function reanalyze() {
    setReanalyzing(true);
    setNotice(null);
    try {
      await api.reanalyze(p.id);
      setNotice("Review queued. The status updates when the worker picks it up.");
      pr.reload();
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : "Could not queue a review.");
    } finally {
      setReanalyzing(false);
    }
  }

  return (
    <>
      <a className="btn-ghost -ml-3 mb-4" href={href("/pulls", { repo: p.repository.id })}>
        <ArrowLeft aria-hidden size={14} /> {p.repository.fullName}
      </a>
      <div className="rise flex flex-col gap-4 lg:flex-row lg:items-start">
        <div className="min-w-0 flex-1">
          <p className="eyebrow mb-2">Pull request #{p.number}</p>
          <h1 className="text-2xl font-medium tracking-tight text-white sm:text-3xl">
            {p.title} <span className="text-white/50">#{p.number}</span>
          </h1>
          <p className="mt-2 break-words text-sm text-white/65">
            by {p.author || "unknown"} · <code className="text-white/80">{p.headRef || "head"}</code> →{" "}
            <code className="text-white/80">{p.baseRef || "base"}</code> · head <code className="text-white/80">{p.headSha.slice(0, 7)}</code> ·
            updated {timeAgo(p.updatedAt)}
          </p>
          <p className="mt-3 max-w-2xl text-[15px] leading-relaxed text-white/70">
            What Ido found in this pull request. Each finding shows its evidence, who found it and whether the verifier
            agreed; reviewers decide what happens to it.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ReviewStateBadge state={p.reviewState} />
          <a className="btn-secondary" href={p.htmlUrl} target="_blank" rel="noreferrer noopener">
            GitHub <ExternalLink aria-hidden size={14} />
          </a>
          {can("resolve") && (
            <button type="button" className="btn-secondary" onClick={reanalyze} disabled={reanalyzing}>
              <RefreshCw aria-hidden size={14} className={reanalyzing ? "animate-spin" : ""} /> Re-run review
            </button>
          )}
        </div>
      </div>
      <p aria-live="polite" className="mt-3 text-sm text-white/85 empty:hidden">
        {notice}
      </p>

      <div className="mt-6 grid gap-3 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <ReviewSummary p={p} />
        <dl className="grid grid-cols-2 gap-2 text-sm">
          {SEVERITIES.map((s) => (
            <div key={s} className="card flex items-center justify-between p-3">
              <dt>
                <SeverityBadge severity={s} />
              </dt>
              <dd className="text-xl font-medium tabular-nums">{counts.bySeverity[s] ?? 0}</dd>
            </div>
          ))}
          <div className="card flex items-center justify-between p-3">
            <dt className="text-xs text-white/70">Agent findings</dt>
            <dd className="text-xl font-medium tabular-nums">{counts.bySource.agent ?? 0}</dd>
          </div>
          <div className="card flex items-center justify-between p-3">
            <dt className="text-xs text-white/70">Static-tool findings</dt>
            <dd className="text-xl font-medium tabular-nums">{counts.bySource.tool ?? 0}</dd>
          </div>
        </dl>
      </div>

      <div role="tablist" aria-label="Pull request views" className="mt-8 flex gap-1 overflow-x-auto border-b border-white/10">
        {(["findings", "jobs", "audit"] as Tab[]).map((t) => (
          <button
            key={t}
            role="tab"
            type="button"
            id={`tab-${t}`}
            aria-selected={tab === t}
            aria-controls={`panel-${t}`}
            className="tab"
            onClick={() => setTab(t)}
          >
            {t === "findings" ? `Findings (${counts.total})` : t === "jobs" ? "Review jobs" : "Audit trail"}
          </button>
        ))}
      </div>

      <section id={`panel-${tab}`} role="tabpanel" aria-labelledby={`tab-${tab}`} className="pt-5">
        {tab === "findings" && (
          <>
            <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-3 text-sm text-white/80">
              <label className="flex items-center gap-2">
                <span>Status</span>
                <select className="input py-1.5" value={status} onChange={(e) => setStatus(e.target.value as FindingStatus | "ALL")}>
                  {STATUS_FILTERS.map((s) => (
                    <option key={s} value={s}>
                      {s === "ALL" ? "All" : STATUS_LABELS[s]}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex items-center gap-2">
                <span>Group by</span>
                <select className="input py-1.5" value={groupBy} onChange={(e) => setGroupBy(e.target.value as GroupBy)}>
                  <option value="severity">Severity</option>
                  <option value="source">Agent / tool</option>
                </select>
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  className="size-4 accent-white"
                  checked={showRejected}
                  onChange={(e) => setShowRejected(e.target.checked)}
                />
                <span>
                  Show findings the <Term k="gate">gate</Term> rejected
                </span>
              </label>
            </div>
            <details className="card mb-5 px-4 py-3 text-sm">
              <summary className="flex cursor-pointer items-center gap-2 text-white/80 hover:text-white">
                <HelpCircle aria-hidden size={15} /> How to read a finding, and what the decisions mean
              </summary>
              <div className="mt-3 grid gap-4 text-white/70 md:grid-cols-2">
                <ul className="space-y-1.5">
                  <li>
                    <span className="text-white">Severity:</span> critical, high, medium or low: how bad it is if it ships.
                  </li>
                  <li>
                    <span className="text-white">Found by:</span> the specialist agent (and model) or static tool (and rule)
                    that reported it.
                  </li>
                  <li>
                    <span className="text-white">Evidence:</span> the exact lines quoted from the diff. Ido checks the quote
                    is really there.
                  </li>
                  <li>
                    <span className="text-white">Verifier:</span> a second model's verdict after re-reading the code.
                  </li>
                </ul>
                <dl className="space-y-1.5">
                  {DECISIONS.map((d) => (
                    <div key={d.action}>
                      <dt className="inline text-white">{d.label}:</dt> <dd className="inline">{d.meaning}</dd>
                    </div>
                  ))}
                  <p className="text-xs text-white/60">Every decision needs a reason and is kept in the audit trail.</p>
                </dl>
              </div>
            </details>
            {findings.loading && !findings.data ? (
              <Loading label="Loading findings" />
            ) : findings.error ? (
              <ErrorState error={findings.error} onRetry={findings.reload} />
            ) : visible.length === 0 ? (
              list.length === 0 ? (
                <Empty title="No findings" icon={SearchX}>
                  {p.latestReview
                    ? "The latest review found nothing that passed the verification gate. Tick “Show findings the gate rejected” to see what was held back."
                    : "This pull request has not been reviewed yet. Findings appear here after the first review."}
                </Empty>
              ) : (
                <Empty title="No findings with this status" icon={ListChecks}>
                  Pick All in the Status filter to see every finding.
                </Empty>
              )
            ) : (
              groups.map(([name, items]) => (
                <section key={name} aria-label={`${name} findings`} className="mb-8">
                  <h2 className="mb-3 flex items-center gap-2 text-sm font-medium capitalize text-white">
                    {groupBy === "severity" ? <SeverityBadge severity={name} /> : name}
                    <span className="font-normal text-white/60">({items.length})</span>
                  </h2>
                  <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
                    {items.map((f) => (
                      <FindingCard
                        key={f.id}
                        f={f}
                        canResolve={can("resolve")}
                        onAction={(finding, action) => setDialog({ f: finding, action })}
                      />
                    ))}
                  </div>
                </section>
              ))
            )}
          </>
        )}

        {tab === "jobs" &&
          (p.jobs.length === 0 ? (
            <Empty title="No review jobs yet">
              A job is one run of the review pipeline. One is queued each time the pull request is opened or updated.
            </Empty>
          ) : (
            <>
              <p className="mb-3 text-sm text-white/65">
                Each job is one run of the review pipeline on one commit. A failed job is retried; its error is shown
                here.
              </p>
              <div className="card overflow-x-auto">
                <table className="w-full min-w-[560px] text-left text-sm">
                  <caption className="sr-only">Review jobs, newest first</caption>
                  <thead className="border-b border-white/10 text-[11px] uppercase tracking-[0.16em] text-white/60">
                    <tr>
                      <th scope="col" className="px-4 py-3 font-medium">Status</th>
                      <th scope="col" className="px-4 py-3 font-medium">Trigger</th>
                      <th scope="col" className="px-4 py-3 font-medium">Commit</th>
                      <th scope="col" className="px-4 py-3 font-medium">Queued</th>
                      <th scope="col" className="px-4 py-3 font-medium">Duration</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/10">
                    {p.jobs.map((j) => (
                      <tr key={j.id}>
                        <td className="px-4 py-3">
                          <span className={`font-medium ${j.status === "succeeded" ? "text-emerald-300" : j.status === "failed" || j.status === "dead" ? "text-rose-300" : "text-white"}`}>
                            {j.status}
                          </span>
                          {j.error && <p className="text-xs text-rose-300">{j.error}</p>}
                        </td>
                        <td className="px-4 py-3 text-white/80">{j.trigger}</td>
                        <td className="px-4 py-3">
                          <code className="text-white/80">{j.commitSha.slice(0, 7)}</code>
                        </td>
                        <td className="px-4 py-3 text-white/80">{formatDate(j.enqueuedAt)}</td>
                        <td className="px-4 py-3 tabular-nums text-white/80">
                          {j.durationSeconds !== null ? `${j.durationSeconds.toFixed(1)} s` : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ))}

        {tab === "audit" && <AuditList load={(page) => api.prAudit(p.id, { page, perPage: 50 })} />}
      </section>

      {dialog && (
        <ResolveDialog
          finding={dialog.f}
          action={dialog.action}
          onClose={() => setDialog(null)}
          onDone={(updated) => {
            setOverrides((o) => ({ ...o, [updated.id]: updated }));
            setDialog(null);
            setNotice(`${updated.key} is now ${STATUS_LABELS[updated.status].toLowerCase()}. The decision is in the audit trail.`);
            pr.reload();
          }}
        />
      )}
    </>
  );
}
