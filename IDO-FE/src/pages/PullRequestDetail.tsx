import { useMemo, useState } from "react";
import { ArrowLeft, ExternalLink, RefreshCw } from "lucide-react";
import { api, ApiError } from "../api";
import { AuditList } from "../components/AuditList";
import { FindingCard } from "../components/FindingCard";
import { ResolveDialog } from "../components/ResolveDialog";
import { Empty, ErrorState, Loading, ReviewStateBadge, SeverityBadge } from "../components/ui";
import { formatDate, href, SEVERITIES, STATUS_LABELS, timeAgo, useAsync } from "../lib";
import { useSession } from "../session";
import type { Finding, FindingStatus, ResolutionAction } from "../types";

type Tab = "findings" | "audit" | "jobs";
type GroupBy = "severity" | "source";

const STATUS_FILTERS: (FindingStatus | "ALL")[] = ["ALL", "OPEN", "RESOLVED", "DISMISSED", "FALSE_POSITIVE"];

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
        <a className="link mb-4 inline-flex items-center gap-1 text-sm" href={href("/pulls")}>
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
      <a className="link mb-3 inline-flex items-center gap-1 text-sm" href={href("/pulls", { repo: p.repository.id })}>
        <ArrowLeft aria-hidden size={14} /> {p.repository.fullName}
      </a>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
        <div className="min-w-0 flex-1">
          <h1 className="text-xl font-semibold text-slate-900 sm:text-2xl dark:text-white">
            {p.title} <span className="font-normal text-slate-500">#{p.number}</span>
          </h1>
          <p className="mt-1 break-words text-sm text-slate-600 dark:text-slate-300">
            by {p.author || "unknown"} · <code>{p.headRef || "head"}</code> → <code>{p.baseRef || "base"}</code> · head{" "}
            <code>{p.headSha.slice(0, 7)}</code> · updated {timeAgo(p.updatedAt)}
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
      <p aria-live="polite" className="mt-2 text-sm text-slate-700 dark:text-slate-200">
        {notice}
      </p>

      <dl className="mt-4 grid grid-cols-2 gap-2 text-sm sm:grid-cols-4 lg:grid-cols-6">
        {SEVERITIES.map((s) => (
          <div key={s} className="card flex items-center justify-between p-3">
            <dt>
              <SeverityBadge severity={s} />
            </dt>
            <dd className="font-semibold">{counts.bySeverity[s] ?? 0}</dd>
          </div>
        ))}
        <div className="card flex items-center justify-between p-3">
          <dt className="text-xs">Agent findings</dt>
          <dd className="font-semibold">{counts.bySource.agent ?? 0}</dd>
        </div>
        <div className="card flex items-center justify-between p-3">
          <dt className="text-xs">Static-tool findings</dt>
          <dd className="font-semibold">{counts.bySource.tool ?? 0}</dd>
        </div>
      </dl>

      <div role="tablist" aria-label="Pull request views" className="mt-6 flex gap-1 border-b border-slate-200 dark:border-slate-800">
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

      <section id={`panel-${tab}`} role="tabpanel" aria-labelledby={`tab-${tab}`} className="pt-4">
        {tab === "findings" && (
          <>
            <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
              <label className="flex items-center gap-2">
                <span>Status</span>
                <select className="input" value={status} onChange={(e) => setStatus(e.target.value as FindingStatus | "ALL")}>
                  {STATUS_FILTERS.map((s) => (
                    <option key={s} value={s}>
                      {s === "ALL" ? "All" : STATUS_LABELS[s]}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex items-center gap-2">
                <span>Group by</span>
                <select className="input" value={groupBy} onChange={(e) => setGroupBy(e.target.value as GroupBy)}>
                  <option value="severity">Severity</option>
                  <option value="source">Agent / tool</option>
                </select>
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={showRejected} onChange={(e) => setShowRejected(e.target.checked)} />
                Show findings the gate rejected
              </label>
            </div>
            {findings.loading && !findings.data ? (
              <Loading label="Loading findings" />
            ) : findings.error ? (
              <ErrorState error={findings.error} onRetry={findings.reload} />
            ) : visible.length === 0 ? (
              <Empty title={list.length === 0 ? "No findings" : "No findings with this status"}>
                {list.length === 0 &&
                  (p.latestReview
                    ? "The latest review found nothing that passed the verification gate."
                    : "This pull request has not been reviewed yet.")}
              </Empty>
            ) : (
              groups.map(([name, items]) => (
                <section key={name} aria-label={`${name} findings`} className="mb-6">
                  <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold capitalize text-slate-900 dark:text-white">
                    {groupBy === "severity" ? <SeverityBadge severity={name} /> : name}
                    <span className="font-normal text-slate-500">({items.length})</span>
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
            <Empty title="No review jobs yet" />
          ) : (
            <div className="card overflow-x-auto">
              <table className="w-full text-left text-sm">
                <caption className="sr-only">Review jobs, newest first</caption>
                <thead className="text-xs uppercase text-slate-500 dark:text-slate-400">
                  <tr>
                    <th scope="col" className="px-4 py-2">Status</th>
                    <th scope="col" className="px-4 py-2">Trigger</th>
                    <th scope="col" className="px-4 py-2">Commit</th>
                    <th scope="col" className="px-4 py-2">Queued</th>
                    <th scope="col" className="px-4 py-2">Duration</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                  {p.jobs.map((j) => (
                    <tr key={j.id}>
                      <td className="px-4 py-2">
                        <span className="font-medium">{j.status}</span>
                        {j.error && <p className="text-xs text-red-700 dark:text-red-300">{j.error}</p>}
                      </td>
                      <td className="px-4 py-2">{j.trigger}</td>
                      <td className="px-4 py-2">
                        <code>{j.commitSha.slice(0, 7)}</code>
                      </td>
                      <td className="px-4 py-2">{formatDate(j.enqueuedAt)}</td>
                      <td className="px-4 py-2">{j.durationSeconds !== null ? `${j.durationSeconds.toFixed(1)} s` : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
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
