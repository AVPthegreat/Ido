import { useEffect, useMemo, useState } from "react";
import { CheckCircle2, ChevronRight, FolderGit2, GitPullRequest, Search } from "lucide-react";
import { api } from "../api";
import { href, navigate, timeAgo, useAsync, useRoute } from "../lib";
import type { PullRequest } from "../types";
import { RepoSelect, useRepoOptions } from "./RepoBits";
import { ReviewModeBadge } from "./ReviewMode";
import { Empty, ErrorState, Loading, Pager, plural, ReviewStateBadge, SeverityCounts } from "./ui";

/** The filter keys kept in the page address (shareable, and the back button works). */
const KEYS = ["repo", "review", "findings", "state", "sort", "q", "page"] as const;
type Key = (typeof KEYS)[number];
type Filters = Record<Key, string>;

const REVIEW_OPTIONS: [string, string][] = [
  ["", "All reviews"],
  ["reviewed", "Reviewed"],
  ["in_progress", "Review in progress"],
  ["failed", "Review failed"],
  ["not_reviewed", "Not reviewed yet"],
];

const FINDINGS_OPTIONS: [string, string][] = [
  ["", "Any findings"],
  ["has", "Has findings"],
  ["clean", "Clean (no findings)"],
  ["critical", "Has a critical finding"],
  ["high", "Has a high finding"],
  ["medium", "Has a medium finding"],
  ["low", "Has a low finding"],
];

function findingsQuery(v: string): { hasFindings?: boolean; severity?: string } {
  if (v === "has") return { hasFindings: true };
  if (v === "clean") return { hasFindings: false };
  if (["critical", "high", "medium", "low"].includes(v)) return { severity: v };
  return {};
}

function reviewed(pr: PullRequest): boolean {
  return (pr.reviewCount ?? 0) > 0 || !!pr.latestReviewMode || !!pr.lastReviewAt || pr.latestJob?.status === "succeeded";
}

function PRRow({ pr }: { pr: PullRequest }) {
  const seen = pr.firstSeenAt ?? pr.updatedAt;
  const clean = pr.findingCounts.total === 0 && reviewed(pr);
  return (
    <li className="group relative flex flex-col gap-2 px-4 py-3.5 transition hover:bg-fg/[0.03] sm:flex-row sm:items-center sm:gap-4 sm:px-5">
      <div className="min-w-0 flex-1">
        <a className="font-medium text-fg after:absolute after:inset-0 after:content-['']" href={href(`/pulls/${pr.id}`)}>
          {pr.title}
        </a>
        <p className="mt-0.5 truncate text-xs text-fg/75">
          #{pr.number} · by {pr.author || "unknown"}
          {pr.state === "closed" && " · closed"}
          {seen && (
            <>
              {" "}
              · {pr.firstSeenAt ? "first seen" : "updated"} {timeAgo(seen)}
            </>
          )}
          {pr.reviewCount !== undefined && pr.reviewCount > 0 && <> · {plural(pr.reviewCount, "review")}</>}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <ReviewModeBadge mode={pr.latestReviewMode} />
        {pr.findingCounts.total > 0 ? (
          <SeverityCounts counts={pr.findingCounts.bySeverity} />
        ) : clean ? (
          pr.latestReviewMode !== "ai" ? (
            <span className="text-xs text-fg/75">No findings</span>
          ) : (
            <span className="inline-flex items-center gap-1 text-xs font-medium text-ok">
              <CheckCircle2 aria-hidden size={13} /> Clean
            </span>
          )
        ) : null}
        <ReviewStateBadge state={pr.reviewState} />
        <ChevronRight aria-hidden size={16} className="hidden text-fg/40 transition group-hover:text-fg sm:block" />
      </div>
    </li>
  );
}

/** Pull requests with filters kept in the address. On the Pull requests page every filter is
 * available and consecutive rows are grouped under their repository; on a repository page the repository is fixed. */
export function PullRequestList({ basePath, fixedRepoId }: { basePath: string; fixedRepoId?: number }) {
  const route = useRoute();
  const f = Object.fromEntries(KEYS.map((k) => [k, route.query.get(k) ?? ""])) as Filters;
  if (!f.sort) f.sort = "newest";
  const page = Number(f.page) || 1;
  const repoId = fixedRepoId !== undefined ? String(fixedRepoId) : f.repo;
  const [q, setQ] = useState(f.q);
  useEffect(() => setQ(f.q), [f.q]);

  const repos = useRepoOptions();
  const prs = useAsync(
    () =>
      api.pullRequests({
        repositoryId: repoId || undefined,
        review: f.review || undefined,
        state: f.state || undefined,
        sort: f.sort,
        q: f.q || undefined,
        ...findingsQuery(f.findings),
        page,
        perPage: 25,
      }),
    [repoId, f.review, f.state, f.sort, f.q, f.findings, page],
  );

  const go = (next: Partial<Filters>) => {
    const merged: Record<string, string> = { ...f, page: "", ...next };
    if (merged.sort === "newest") merged.sort = "";
    if (fixedRepoId !== undefined) merged.repo = "";
    navigate(basePath, merged);
  };
  const filtered = Boolean(f.review || f.findings || f.state || f.q || (fixedRepoId === undefined && f.repo) || f.sort !== "newest");

  const groups = useMemo(() => {
    const rows = prs.data?.data ?? [];
    if (repoId) return [{ id: Number(repoId), name: "", rows }];
    // Consecutive runs, so the list stays strictly in the chosen order (newest first by
    // default): a new repository heading starts whenever the repository changes.
    const out: { id: number; name: string; rows: PullRequest[] }[] = [];
    for (const pr of rows) {
      const last = out[out.length - 1];
      if (last && last.id === pr.repository.id) last.rows.push(pr);
      else out.push({ id: pr.repository.id, name: pr.repository.fullName, rows: [pr] });
    }
    return out;
  }, [prs.data, repoId]);

  const total = prs.data?.pagination.total;

  return (
    <>
      <form
        role="search"
        aria-label="Filter pull requests"
        className="mb-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-6"
        onSubmit={(e) => {
          e.preventDefault();
          go({ q: q.trim() });
        }}
      >
        {fixedRepoId === undefined && (
          <label className="lg:col-span-2">
            <span className="sr-only">Repository</span>
            <RepoSelect id="pr-repo" value={f.repo} onChange={(v) => go({ repo: v })} repos={repos} className="w-full" />
          </label>
        )}
        <label>
          <span className="sr-only">Review status</span>
          <select className="input w-full" value={f.review} onChange={(e) => go({ review: e.target.value })}>
            {REVIEW_OPTIONS.map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span className="sr-only">Findings</span>
          <select className="input w-full" value={f.findings} onChange={(e) => go({ findings: e.target.value })}>
            {FINDINGS_OPTIONS.map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span className="sr-only">Pull request state</span>
          <select className="input w-full" value={f.state} onChange={(e) => go({ state: e.target.value })}>
            <option value="">Open and closed</option>
            <option value="open">Open</option>
            <option value="closed">Closed</option>
          </select>
        </label>
        <label>
          <span className="sr-only">Sort</span>
          <select className="input w-full" value={f.sort} onChange={(e) => go({ sort: e.target.value })}>
            <option value="newest">Newest first</option>
            <option value="updated">Recently updated</option>
          </select>
        </label>
        <div className={`flex gap-2 sm:col-span-2 ${fixedRepoId === undefined ? "lg:col-span-6" : "lg:col-span-2"}`}>
          <label htmlFor="pr-search" className="sr-only">
            Search pull requests
          </label>
          <div className="relative flex-1">
            <Search aria-hidden size={16} className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-fg/70" />
            <input
              id="pr-search"
              className="input w-full pl-10"
              placeholder="Title or #number"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <button className="btn-secondary justify-center" type="submit">
            Search
          </button>
          {filtered && (
            <button
              type="button"
              className="btn-ghost"
              onClick={() => {
                setQ("");
                navigate(basePath);
              }}
            >
              Clear filters
            </button>
          )}
        </div>
      </form>

      {total !== undefined && (
        <p className="mb-3 text-sm text-fg/80" aria-live="polite">
          {total === 1 ? "1 pull request matches" : `${total} pull requests match`}
          {f.sort === "updated" ? ", most recently updated first." : ", newest first."}
          {prs.loading && " Updating…"}
        </p>
      )}

      {prs.loading && !prs.data ? (
        <Loading label="Loading pull requests" />
      ) : prs.error ? (
        <ErrorState error={prs.error} onRetry={prs.reload} />
      ) : prs.data && prs.data.data.length === 0 ? (
        filtered ? (
          <Empty title="No pull requests match these filters" icon={Search}>
            Loosen a filter, search for a title or a number such as <code>#42</code>, or press Clear filters.
          </Empty>
        ) : fixedRepoId !== undefined ? (
          <Empty title="No pull requests reviewed here yet" icon={GitPullRequest}>
            Ido reviews a pull request in this repository as soon as one is opened or updated. It appears here after
            its first review.
          </Empty>
        ) : (
          <Empty title="No pull requests yet" icon={GitPullRequest}>
            Open or update a pull request in a repository where the Ido GitHub App is installed. Ido reviews it
            automatically, usually within a minute, and it appears here.
          </Empty>
        )
      ) : (
        prs.data && (
          <>
            <div className="space-y-5">
              {groups.map((g, i) => (
                <section key={`${g.id}-${i}`} aria-label={g.name ? `${g.name} pull requests` : "Pull requests"}>
                  {g.name && (
                    <h2 className="mb-2 flex items-center gap-2 text-sm font-medium text-fg">
                      <FolderGit2 aria-hidden size={15} className="text-fg/70" />
                      <a className="link" href={href(`/repositories/${g.id}`)}>
                        {g.name}
                      </a>
                      <span className="font-normal tabular-nums text-fg/70">({g.rows.length})</span>
                    </h2>
                  )}
                  <ul className="card divide-y divide-fg/10">
                    {g.rows.map((pr) => (
                      <PRRow key={pr.id} pr={pr} />
                    ))}
                  </ul>
                </section>
              ))}
            </div>
            <Pager p={prs.data.pagination} onPage={(p) => go({ page: String(p) })} />
          </>
        )
      )}
    </>
  );
}
