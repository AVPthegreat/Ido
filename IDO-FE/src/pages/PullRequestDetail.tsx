import { useMemo, useState } from "react";
import {
  ArrowLeft,
  CheckCircle2,
  ExternalLink,
  HelpCircle,
  ListChecks,
  MessageSquareText,
  RefreshCw,
  SearchX,
} from "lucide-react";
import { api, ApiError } from "../api";
import { AuditList } from "../components/AuditList";
import { FindingCard } from "../components/FindingCard";
import { ResolveDialog } from "../components/ResolveDialog";
import { isStaticOnly, REVIEW_MODE_EXPLAIN, ReviewModeBadge } from "../components/ReviewMode";
import {
  Empty,
  ErrorState,
  Loading,
  plural,
  ReviewStateBadge,
  Section,
  SeverityBadge,
  SeverityCounts,
  severityPhrase,
  Term,
} from "../components/ui";
import { DECISIONS } from "../glossary";
import { formatDate, href, SEVERITIES, STATUS_LABELS, timeAgo, useAsync } from "../lib";
import { useSession } from "../session";
import type {
  Finding,
  FindingStatus,
  PullRequestDetail as PRDetail,
  ResolutionAction,
  ReviewMode,
} from "../types";

type GroupBy = "severity" | "source";

const STATUS_FILTERS: (FindingStatus | "ALL")[] = ["ALL", "OPEN", "RESOLVED", "DISMISSED", "FALSE_POSITIVE"];

const PIPELINE_LABEL: Record<string, string> = {
  single: "single AI reviewer",
  multi: "multi-agent AI review",
  static: "static tools only",
};

const JOB_STATUS: Record<string, string> = {
  queued: "Waiting",
  running: "Running",
  succeeded: "Finished",
  failed: "Failed",
  dead: "Failed (gave up)",
};

function times(n: number): string {
  return n === 1 ? "once" : n === 2 ? "twice" : `${n} times`;
}

/** How the latest review ran, from the newest field the API sent. */
function latestMode(p: PRDetail): string | null {
  return (
    p.latestReview?.mode ??
    p.latestReviewMode ??
    p.reviews?.[0]?.mode ??
    (p.latestReview?.pipeline === "static" ? "static_only" : null)
  );
}

function reviewCountOf(p: PRDetail): number {
  return (
    p.reviewCount ??
    p.reviews?.length ??
    (p.jobs.filter((j) => j.status === "succeeded").length || (p.latestReview ? 1 : 0))
  );
}

/** The plain answer at the top of the page: what Ido did on this PR and what it found. */
function Answer({ p }: { p: PRDetail }) {
  const r = p.latestReview;
  const job = p.latestJob ?? p.jobs[0] ?? null;
  const running = !!job && (job.status === "queued" || job.status === "running");
  const failed = !!job && (job.status === "failed" || job.status === "dead");
  const mode = latestMode(p);
  const staticOnly = isStaticOnly(mode);
  const reason = r?.modeReason || (mode ? REVIEW_MODE_EXPLAIN[mode as ReviewMode] : null);
  const n = p.findingCounts.total;
  const sev = severityPhrase(p.findingCounts.bySeverity);
  const posted = !!r?.commentId;

  if (!r)
    return (
      <p className="text-[15px] leading-relaxed text-fg">
        {running
          ? "Ido is reviewing this pull request now. The result appears here in a minute or two."
          : failed
            ? "Ido tried to review this pull request, but the review failed. Review history below shows the error."
            : "Ido has not reviewed this pull request yet. It reviews a pull request when it is opened or gets new commits."}
      </p>
    );

  const lead = `Ido reviewed this pull request ${times(Math.max(reviewCountOf(p), 1))}.`;
  let body: string;
  if (n > 0)
    body = `The latest review found ${plural(n, "issue")}${sev ? ` (${sev})` : ""}${
      posted ? " and posted them as comments on GitHub." : ". They were not posted on GitHub."
    }`;
  else if (staticOnly) body = "The latest review found no issues.";
  else body = `Clean: Ido found no bugs in the latest review${posted ? ", and posted a comment on GitHub saying so." : "."}`;
  return (
    <div className="space-y-2 text-[15px] leading-relaxed text-fg">
      <p>
        {n === 0 && !staticOnly && (
          <CheckCircle2 aria-hidden size={16} className="mr-1.5 inline -translate-y-px text-ok" />
        )}
        {lead} {body}
      </p>
      {staticOnly && (
        <p className="text-sm text-fg/85">
          <ReviewModeBadge mode={mode} /> {reason ? `${reason.trim().replace(/\.$/, "")}. ` : ""}
          The AI did not read this change, so an AI review may find more.
        </p>
      )}
      {(running || (failed && job?.commitSha !== r.commitSha)) && (
        <p className="text-sm text-fg/80">
          {running
            ? "A new review is running now; this page shows the last finished one."
            : "The most recent review attempt failed; this page shows the last one that finished."}
        </p>
      )}
    </div>
  );
}

function CountsLine({ p }: { p: PRDetail }) {
  const c = p.findingCounts;
  if (c.total === 0) return null;
  const agent = c.bySource.agent ?? 0;
  const tool = c.bySource.tool ?? 0;
  const by = [agent > 0 && `AI agents (${agent})`, tool > 0 && `static tools (${tool})`].filter(Boolean);
  return (
    <p className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-sm text-fg/80">
      <SeverityCounts counts={c.bySeverity} />
      {by.length > 0 && <span>Found by {by.join(" and ")}</span>}
      {c.open !== c.total && <span>· {c.open} still open</span>}
    </p>
  );
}

function PostedOnGitHub({ p }: { p: PRDetail }) {
  const r = p.latestReview;
  if (!r) return null;
  return (
    <details className="card mt-4 px-4 py-3 text-sm sm:px-5">
      <summary className="flex cursor-pointer flex-wrap items-center gap-x-2 gap-y-1 text-fg/85 hover:text-fg">
        <MessageSquareText aria-hidden size={15} />
        <span className="font-medium text-fg">What Ido posted on GitHub</span>
        <span className="text-xs text-fg/70">
          the summary comment of the latest review · {PIPELINE_LABEL[r.pipeline] ?? r.pipeline} · commit{" "}
          <code>{r.commitSha.slice(0, 7)}</code> · {r.createdAt ? timeAgo(r.createdAt) : "time unknown"}
          {r.commentId ? "" : " · not posted"}
        </span>
      </summary>
      <p className="mt-3 max-h-96 overflow-y-auto whitespace-pre-wrap break-words leading-relaxed text-fg/85">
        {r.summary || "No summary text was recorded for this review."}
      </p>
    </details>
  );
}

const TH = "px-4 py-2.5 font-medium";

function cost(usd: number | null | undefined): string {
  if (usd === null || usd === undefined) return "n/a";
  if (usd === 0) return "free";
  return `$${usd.toFixed(usd < 0.01 ? 4 : 2)}`;
}

function ReviewHistory({ p }: { p: PRDetail }) {
  const reviews = p.reviews;
  if (reviews && reviews.length > 0)
    return (
      <div className="card overflow-x-auto">
        <table className="w-full min-w-[640px] text-left text-sm">
          <caption className="sr-only">Reviews, newest first</caption>
          <thead className="border-b border-fg/10 text-[11px] uppercase tracking-[0.16em] text-fg/80">
            <tr>
              <th scope="col" className={TH}>When</th>
              <th scope="col" className={TH}>Commit</th>
              <th scope="col" className={TH}>How it ran</th>
              <th scope="col" className={TH}>Findings</th>
              <th scope="col" className={TH}>AI cost</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-fg/10">
            {reviews.map((r) => {
              const why = r.mode !== "ai" ? r.modeReason || REVIEW_MODE_EXPLAIN[r.mode] : null;
              return (
                <tr key={r.id} className="align-top">
                  <td className="whitespace-nowrap px-4 py-2.5 text-fg/85" title={formatDate(r.createdAt)}>
                    {timeAgo(r.createdAt)}
                  </td>
                  <td className="px-4 py-2.5">
                    <code className="text-fg/80">{r.commitSha.slice(0, 7)}</code>
                  </td>
                  <td className="px-4 py-2.5">
                    <ReviewModeBadge mode={r.mode} />
                    {why && <p className="mt-1 max-w-xs text-xs text-fg/75">{why}</p>}
                  </td>
                  <td className="px-4 py-2.5 text-fg/85">
                    {r.findingCount > 0 ? plural(r.findingCount, "issue") : "None"}
                    {r.findingCount > 0 && <span className="block text-xs text-fg/70">{severityPhrase(r.bySeverity)}</span>}
                    <span className="block text-xs text-fg/70">{r.commentPosted ? "posted on GitHub" : "not posted"}</span>
                  </td>
                  <td className="px-4 py-2.5 tabular-nums text-fg/85">{cost(r.costUsd)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  if (p.jobs.length === 0)
    return <p className="text-sm text-fg/80">No reviews yet. Ido runs one each time the pull request is opened or gets new commits.</p>;
  return (
    <div className="card overflow-x-auto">
      <table className="w-full min-w-[560px] text-left text-sm">
        <caption className="sr-only">Review runs, newest first</caption>
        <thead className="border-b border-fg/10 text-[11px] uppercase tracking-[0.16em] text-fg/80">
          <tr>
            <th scope="col" className={TH}>Result</th>
            <th scope="col" className={TH}>Why it ran</th>
            <th scope="col" className={TH}>Commit</th>
            <th scope="col" className={TH}>Queued</th>
            <th scope="col" className={TH}>Took</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-fg/10">
          {p.jobs.map((j) => (
            <tr key={j.id} className="align-top">
              <td className="px-4 py-2.5">
                <span
                  className={`font-medium ${j.status === "succeeded" ? "text-ok" : j.status === "failed" || j.status === "dead" ? "text-danger" : "text-fg"}`}
                >
                  {JOB_STATUS[j.status] ?? j.status}
                </span>
                {j.error && <p className="text-xs text-danger">{j.error}</p>}
              </td>
              <td className="px-4 py-2.5 text-fg/80">{j.trigger.replace(/_/g, " ")}</td>
              <td className="px-4 py-2.5">
                <code className="text-fg/80">{j.commitSha.slice(0, 7)}</code>
              </td>
              <td className="px-4 py-2.5 text-fg/80">{formatDate(j.enqueuedAt)}</td>
              <td className="px-4 py-2.5 tabular-nums text-fg/80">
                {j.durationSeconds !== null ? `${j.durationSeconds.toFixed(1)} s` : "n/a"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PullRequestDetail({ id }: { id: number }) {
  const { can } = useSession();
  const pr = useAsync(() => api.pullRequest(id), [id]);
  const [showRejected, setShowRejected] = useState(false);
  const findings = useAsync(() => api.findings(id, { includeRejected: showRejected }), [id, showRejected]);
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
  const historyCount = p.reviews?.length ?? p.jobs.length;
  const seen = p.firstSeenAt ?? p.updatedAt;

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
      <nav aria-label="Back" className="-ml-3 mb-3 flex flex-wrap gap-1">
        <a className="btn-ghost" href={href("/pulls")}>
          <ArrowLeft aria-hidden size={14} /> Pull requests
        </a>
        <a className="btn-ghost" href={href(`/repositories/${p.repository.id}`)}>
          {p.repository.fullName}
        </a>
      </nav>
      <div className="rise flex flex-col gap-3 lg:flex-row lg:items-start">
        <div className="min-w-0 flex-1">
          <h1 className="text-xl font-medium leading-snug tracking-tight text-fg sm:text-2xl">
            {p.title} <span className="text-fg/70">#{p.number}</span>
          </h1>
          <p className="mt-1.5 break-words text-sm text-fg/75">
            {p.repository.fullName} · by {p.author || "unknown"} · <code>{p.headRef || "head"}</code> →{" "}
            <code>{p.baseRef || "base"}</code>
            {p.state === "closed" && " · closed"}
            {seen && (
              <>
                {" "}
                · {p.firstSeenAt ? "first seen" : "updated"} {timeAgo(seen)}
              </>
            )}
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
      <p aria-live="polite" className="mt-3 text-sm text-fg/85 empty:hidden">
        {notice}
      </p>

      <div className="card rise mt-5 p-4 sm:p-5">
        <Answer p={p} />
        <CountsLine p={p} />
      </div>
      <PostedOnGitHub p={p} />

      <Section
        id="findings"
        title="Findings"
        count={counts.total}
        defaultOpen={counts.total > 0}
        explain="Problems Ido found in the latest review, with the evidence for each. Reviewers decide on each one: resolve, dismiss or mark it a false positive."
      >
        <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-3 text-sm text-fg/80">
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
              className="size-4 accent-[var(--accent)]"
              checked={showRejected}
              onChange={(e) => setShowRejected(e.target.checked)}
            />
            <span>
              Show findings the <Term k="gate">gate</Term> rejected
            </span>
          </label>
        </div>
        <details className="card mb-5 px-4 py-3 text-sm">
          <summary className="flex cursor-pointer items-center gap-2 text-fg/80 hover:text-fg">
            <HelpCircle aria-hidden size={15} /> How to read a finding, and what the decisions mean
          </summary>
          <div className="mt-3 grid gap-4 text-fg/80 md:grid-cols-2">
            <ul className="space-y-1.5">
              <li>
                <span className="text-fg">Severity:</span> critical, high, medium or low: how bad it is if it ships.
              </li>
              <li>
                <span className="text-fg">Found by:</span> the AI agent (and model) or static tool (and rule) that
                reported it.
              </li>
              <li>
                <span className="text-fg">Evidence:</span> the exact lines quoted from the change. Ido checks the quote
                is really there.
              </li>
              <li>
                <span className="text-fg">Verifier:</span> a second model's verdict after re-reading the code.
              </li>
            </ul>
            <dl className="space-y-1.5">
              {DECISIONS.map((d) => (
                <div key={d.action}>
                  <dt className="inline text-fg">{d.label}:</dt> <dd className="inline">{d.meaning}</dd>
                </div>
              ))}
              <p className="text-xs text-fg/80">Every decision needs a reason and is kept in the audit trail.</p>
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
            <section key={name} aria-label={`${name} findings`} className="mb-6">
              <h3 className="mb-2.5 flex items-center gap-2 text-sm font-medium capitalize text-fg">
                {groupBy === "severity" ? <SeverityBadge severity={name} /> : name}
                <span className="font-normal text-fg/80">({items.length})</span>
              </h3>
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
      </Section>

      <Section
        id="history"
        title="Review history"
        count={historyCount}
        explain="One row per time Ido reviewed this pull request (each push it reviewed): when, which commit, whether the AI ran, and what it found."
      >
        <ReviewHistory p={p} />
      </Section>

      <Section
        id="audit"
        title="Audit trail"
        explain="Every step Ido and people took on this pull request, in order. Entries can never be edited."
      >
        <AuditList load={(page) => api.prAudit(p.id, { page, perPage: 50 })} />
      </Section>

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
