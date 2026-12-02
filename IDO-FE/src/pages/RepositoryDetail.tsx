import { ArrowLeft, ExternalLink, FileCode2, History } from "lucide-react";
import { api, ApiError } from "../api";
import { PullRequestList } from "../components/PullRequestList";
import { InstallStatus, SeverityBar } from "../components/RepoBits";
import { ErrorState, Loading, PageHeader, plural, Section, SeverityBadge, StatusBadge } from "../components/ui";
import { href, timeAgo, useAsync } from "../lib";
import type { Repository } from "../types";

/** One repository. Uses GET /repositories/:id; an older API without it falls back to the list. */
async function loadRepository(id: number): Promise<Repository> {
  try {
    return await api.repository(id);
  } catch (err) {
    if (!(err instanceof ApiError) || (err.status !== 404 && err.status !== 405)) throw err;
    for (let page = 1; page <= 5; page++) {
      const res = await api.repositories({ page, perPage: 100 });
      const hit = res.data.find((r) => r.id === id);
      if (hit) return hit;
      if (page >= res.pagination.totalPages) break;
    }
    throw err;
  }
}

function Health({ r }: { r: Repository }) {
  const open = r.openBySeverity;
  const openTotal = open ? Object.values(open).reduce((a, b) => a + b, 0) : r.openFindingCount;
  return (
    <section aria-labelledby="health-h" className="card rise p-4 sm:p-5">
      <h2 id="health-h" className="eyebrow mb-1">
        Health
      </h2>
      <p className="mb-4 text-sm text-fg/75">How much Ido has reviewed here, and what is still open.</p>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-4 text-sm sm:grid-cols-4">
        <div>
          <dt className="text-xs text-fg/75">Pull requests</dt>
          <dd className="mt-0.5 text-xl font-medium tabular-nums">{r.pullRequestCount}</dd>
        </div>
        {r.reviewCount !== undefined && (
          <div>
            <dt className="text-xs text-fg/75">Reviews run</dt>
            <dd className="mt-0.5 text-xl font-medium tabular-nums">{r.reviewCount}</dd>
          </div>
        )}
        <div>
          <dt className="text-xs text-fg/75">Open findings</dt>
          <dd className="mt-0.5 text-xl font-medium tabular-nums">{openTotal}</dd>
        </div>
        <div>
          <dt className="text-xs text-fg/75">{r.lastReviewAt !== undefined ? "Last review" : "Last activity"}</dt>
          <dd className="mt-0.5 font-medium leading-7">{timeAgo(r.lastReviewAt ?? r.lastActivityAt)}</dd>
        </div>
      </dl>
      {open && openTotal > 0 && (
        <div className="mt-4 text-xs text-fg/80">
          <p className="mb-1.5">Open findings by severity, from the latest review of each pull request</p>
          <SeverityBar counts={open} />
        </div>
      )}
      <p className="mt-4 border-t border-fg/10 pt-3 text-sm">
        <InstallStatus inst={r.installation} />
      </p>
      <p className="mt-1 text-xs text-fg/75">
        Installed on {r.installation.account} · default branch <code>{r.defaultBranch}</code>
      </p>
    </section>
  );
}

function LatestFindings({ repositoryId }: { repositoryId: number }) {
  const res = useAsync(() => api.allFindings({ repositoryId, perPage: 8 }), [repositoryId]);
  if (res.loading && !res.data) return <Loading label="Loading findings" />;
  if (res.error)
    return res.error instanceof ApiError && res.error.status === 404 ? (
      <p className="text-sm text-fg/80">
        This server cannot list findings across pull requests yet. Open a pull request below to see its findings.
      </p>
    ) : (
      <ErrorState error={res.error} onRetry={res.reload} />
    );
  const rows = res.data?.data ?? [];
  if (rows.length === 0)
    return (
      <p className="text-sm text-fg/80">
        No findings yet. When a review finds a problem in this repository's pull requests, it is listed here.
      </p>
    );
  return (
    <ul className="card divide-y divide-fg/10">
      {rows.map((f) => (
        <li key={f.id} className="group relative flex flex-col gap-1.5 px-4 py-3 hover:bg-fg/[0.03] sm:flex-row sm:items-center sm:gap-3 sm:px-5">
          <SeverityBadge severity={f.severity} />
          <div className="min-w-0 flex-1">
            <a className="text-sm font-medium text-fg after:absolute after:inset-0 after:content-['']" href={href(`/pulls/${f.pullRequestId}`)}>
              {f.title}
            </a>
            <p className="mt-0.5 inline-flex max-w-full items-center gap-1 truncate text-xs text-fg/75">
              <FileCode2 aria-hidden size={12} className="shrink-0" />
              <code className="truncate">
                {f.filePath}:{f.lineStart}
              </code>
              {f.createdAt && <span> · {timeAgo(f.createdAt)}</span>}
            </p>
          </div>
          <StatusBadge status={f.status} />
        </li>
      ))}
    </ul>
  );
}

export function RepositoryDetail({ id }: { id: number }) {
  const repo = useAsync(() => loadRepository(id), [id]);
  const back = (
    <a className="btn-ghost -ml-3 mb-3" href={href("/repositories")}>
      <ArrowLeft aria-hidden size={14} /> Repositories
    </a>
  );
  if (repo.loading && !repo.data) return <Loading label="Loading repository" />;
  if (repo.error || !repo.data)
    return (
      <>
        {back}
        {repo.error && <ErrorState error={repo.error} onRetry={repo.reload} />}
      </>
    );
  const r = repo.data;
  return (
    <>
      {back}
      <PageHeader
        eyebrow="Repository"
        title={<span className="break-all">{r.fullName}</span>}
        description={
          r.pullRequestCount > 0
            ? `Ido has reviewed ${plural(r.pullRequestCount, "pull request")} here. Below: how the repository is doing, its pull requests and the latest findings.`
            : "Ido has not reviewed a pull request here yet. It reviews the next one that is opened or updated."
        }
      >
        <a className="btn-secondary" href={`https://github.com/${r.fullName}`} target="_blank" rel="noreferrer noopener">
          GitHub <ExternalLink aria-hidden size={14} />
        </a>
        <a className="btn-secondary" href={href("/audit", { repo: r.id })}>
          <History aria-hidden size={14} /> Audit trail
        </a>
      </PageHeader>
      <div className="flex flex-wrap gap-2">
        {r.demo && <span className="tag">Demo data</span>}
        {!r.active && <span className="tag">Inactive</span>}
      </div>

      <Health r={r} />

      <section aria-labelledby="repo-prs-h" className="mt-8">
        <h2 id="repo-prs-h" className="text-base font-medium text-fg">
          Pull requests
        </h2>
        <p className="mb-3 mt-0.5 text-sm text-fg/75">Every pull request Ido has seen in this repository, newest first.</p>
        <PullRequestList basePath={`/repositories/${r.id}`} fixedRepoId={r.id} />
      </section>

      <Section
        id="repo-findings"
        title="Latest findings"
        defaultOpen={r.pullRequestCount > 0 && (r.openFindingCount > 0 || (r.findingCount ?? 0) > 0)}
        explain="The newest problems Ido found in this repository's pull requests. Open one to see the evidence and decide on it."
      >
        <LatestFindings repositoryId={r.id} />
      </Section>

      <p className="mt-8 text-sm text-fg/80">
        Every webhook, review step and decision for this repository is in the{" "}
        <a className="link" href={href("/audit", { repo: r.id })}>
          audit trail
        </a>
        .
      </p>
    </>
  );
}
