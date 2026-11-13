import { useState } from "react";
import { ChevronRight, GitPullRequest, Search } from "lucide-react";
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
      <PageHeader
        eyebrow="Reviews"
        title="Pull requests"
        description="Every pull request Ido has reviewed, newest first, with where its review stands and how many findings it has at each severity. Open one to read the findings and decide on them."
      />
      <form
        role="search"
        className="mb-5 flex flex-col gap-2 sm:flex-row"
        onSubmit={(e) => {
          e.preventDefault();
          go({ q: q.trim() });
        }}
      >
        <label htmlFor="pr-repo" className="sr-only">
          Repository
        </label>
        <select id="pr-repo" className="input sm:w-64" value={repo} onChange={(e) => go({ repo: e.target.value })}>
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
          <Search aria-hidden size={16} className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-white/50" />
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
      </form>

      {prs.loading && !prs.data ? (
        <Loading label="Loading pull requests" />
      ) : prs.error ? (
        <ErrorState error={prs.error} onRetry={prs.reload} />
      ) : prs.data && prs.data.data.length === 0 ? (
        query || repo ? (
          <Empty title="No pull requests found" icon={Search}>
            Nothing matches this search or repository. Try another title, a number such as <code>#42</code>, or All
            repositories.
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
            <ul className="card divide-y divide-white/10">
              {prs.data.data.map((pr) => (
                <li key={pr.id} className="group relative flex flex-col gap-3 p-4 transition hover:bg-white/[0.03] sm:flex-row sm:items-center sm:p-5">
                  <div className="min-w-0 flex-1">
                    <a className="text-[15px] font-medium text-white after:absolute after:inset-0 after:content-['']" href={href(`/pulls/${pr.id}`)}>
                      {pr.title}
                    </a>
                    <p className="mt-1 truncate text-xs text-white/60">
                      {pr.repository.fullName} <span className="text-white/80">#{pr.number}</span> · by{" "}
                      {pr.author || "unknown"} · updated {timeAgo(pr.updatedAt)}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {SEVERITIES.filter((s) => pr.findingCounts.bySeverity[s]).map((s) => (
                      <span key={s} className="inline-flex items-center gap-1">
                        <SeverityBadge severity={s} />
                        <span className="text-xs font-medium tabular-nums text-white/80" aria-label={`${pr.findingCounts.bySeverity[s]} ${s}`}>
                          ×{pr.findingCounts.bySeverity[s]}
                        </span>
                      </span>
                    ))}
                    {pr.findingCounts.total === 0 && <span className="text-xs text-white/60">No findings</span>}
                    <ReviewStateBadge state={pr.reviewState} />
                    <ChevronRight aria-hidden size={16} className="hidden text-white/40 transition group-hover:text-white sm:block" />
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
