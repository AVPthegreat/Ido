import { useState } from "react";
import { Search } from "lucide-react";
import { api } from "../api";
import { Empty, ErrorState, Loading, PageHeader, Pager, ReviewStateBadge, SeverityBadge } from "../components/ui";
import { href, navigate, SEVERITIES, timeAgo, useAsync, useRoute } from "../lib";

export function PullRequests() {
  const route = useRoute();
  const repo = route.query.get("repo") ?? "";
  const query = route.query.get("q") ?? "";
  const page = Number(route.query.get("page") ?? "1") || 1;
  const [q, setQ] = useState(query);

  const repos = useAsync(() => api.repositories({ perPage: 100 }), []);
  const prs = useAsync(
    () => api.pullRequests({ repositoryId: repo || undefined, q: query, page, perPage: 20 }),
    [repo, query, page],
  );

  const go = (next: { repo?: string; q?: string; page?: number }) =>
    navigate("/pulls", { repo: next.repo ?? repo, q: next.q ?? query, page: next.page ?? 1 });

  return (
    <>
      <PageHeader title="Pull requests" />
      <form
        role="search"
        className="mb-4 flex flex-col gap-2 sm:flex-row"
        onSubmit={(e) => {
          e.preventDefault();
          go({ q: q.trim() });
        }}
      >
        <label htmlFor="pr-repo" className="sr-only">
          Repository
        </label>
        <select
          id="pr-repo"
          className="input sm:w-64"
          value={repo}
          onChange={(e) => go({ repo: e.target.value })}
        >
          <option value="">All repositories</option>
          {repos.data?.data.map((r) => (
            <option key={r.id} value={r.id}>
              {r.fullName}
            </option>
          ))}
        </select>
        <label htmlFor="pr-search" className="sr-only">
          Search pull requests
        </label>
        <div className="relative flex-1">
          <Search aria-hidden size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
          <input
            id="pr-search"
            className="input w-full pl-9"
            placeholder="Title or #number"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </div>
        <button className="btn-secondary" type="submit">
          Search
        </button>
      </form>

      {prs.loading && !prs.data ? (
        <Loading label="Loading pull requests" />
      ) : prs.error ? (
        <ErrorState error={prs.error} onRetry={prs.reload} />
      ) : prs.data && prs.data.data.length === 0 ? (
        <Empty title="No pull requests found">
          {query || repo
            ? "Try a different search or repository."
            : "Ido starts a review automatically when a pull request is opened or updated."}
        </Empty>
      ) : (
        prs.data && (
          <>
            <ul className="card divide-y divide-slate-100 dark:divide-slate-800">
              {prs.data.data.map((pr) => (
                <li key={pr.id} className="flex flex-col gap-2 p-4 sm:flex-row sm:items-center">
                  <div className="min-w-0 flex-1">
                    <a className="link font-medium" href={href(`/pulls/${pr.id}`)}>
                      {pr.title}
                    </a>
                    <p className="mt-0.5 truncate text-xs text-slate-500 dark:text-slate-400">
                      {pr.repository.fullName} #{pr.number} · by {pr.author || "unknown"} · updated{" "}
                      {timeAgo(pr.updatedAt)}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {SEVERITIES.filter((s) => pr.findingCounts.bySeverity[s]).map((s) => (
                      <span key={s} className="inline-flex items-center gap-1">
                        <SeverityBadge severity={s} />
                        <span className="text-xs font-medium" aria-label={`${pr.findingCounts.bySeverity[s]} ${s}`}>
                          ×{pr.findingCounts.bySeverity[s]}
                        </span>
                      </span>
                    ))}
                    <ReviewStateBadge state={pr.reviewState} />
                    {pr.latestJob && (
                      <span className="text-xs text-slate-500 dark:text-slate-400">job {pr.latestJob.status}</span>
                    )}
                  </div>
                </li>
              ))}
            </ul>
            <Pager p={prs.data.pagination} onPage={(p) => go({ page: p })} />
          </>
        )
      )}
    </>
  );
}
