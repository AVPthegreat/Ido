import { useState } from "react";
import { CheckCircle2, CircleAlert, PauseCircle, Search } from "lucide-react";
import { api } from "../api";
import { Empty, ErrorState, Loading, PageHeader, Pager, Stat } from "../components/ui";
import { actionLabel, href, pct, timeAgo, useAsync } from "../lib";
import type { Installation } from "../types";

function InstallStatus({ inst }: { inst: Installation }) {
  if (inst.status === "suspended")
    return (
      <span className="inline-flex items-center gap-1 text-amber-800 dark:text-amber-300">
        <PauseCircle aria-hidden size={14} /> App suspended
      </span>
    );
  if (inst.status === "removed")
    return (
      <span className="inline-flex items-center gap-1 text-red-800 dark:text-red-300">
        <CircleAlert aria-hidden size={14} /> App removed
      </span>
    );
  if (!inst.webhookActive)
    return (
      <span className="inline-flex items-center gap-1 text-amber-800 dark:text-amber-300">
        <CircleAlert aria-hidden size={14} /> Installed, no webhook yet
      </span>
    );
  return (
    <span className="inline-flex items-center gap-1 text-emerald-800 dark:text-emerald-300">
      <CheckCircle2 aria-hidden size={14} /> Webhook active · last event {timeAgo(inst.lastEventAt)}
    </span>
  );
}

export function Repositories() {
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const summary = useAsync(() => api.summary(), []);
  const repos = useAsync(() => api.repositories({ q: query, page, perPage: 20 }), [query, page]);

  const s = summary.data;
  const decided = s ? s.findings.resolved + s.findings.dismissed + s.findings.falsePositive : 0;

  return (
    <>
      <PageHeader title="Repositories" />
      {summary.error ? (
        <ErrorState error={summary.error} onRetry={summary.reload} />
      ) : (
        s && (
          <dl className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="Repositories" value={s.repositories} />
            <Stat label="Pull requests" value={s.pullRequests} />
            <Stat label="Open findings" value={s.findings.open} hint={`${s.findings.total} posted in latest reviews`} />
            <Stat
              label="Human dismissal rate"
              value={decided ? pct((s.findings.dismissed + s.findings.falsePositive) / decided) : "n/a"}
              hint={`${decided} findings decided by reviewers`}
            />
          </dl>
        )
      )}

      <form
        role="search"
        className="mb-4 flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setQuery(q.trim());
        }}
      >
        <label htmlFor="repo-search" className="sr-only">
          Search repositories
        </label>
        <div className="relative flex-1">
          <Search aria-hidden size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
          <input
            id="repo-search"
            className="input w-full pl-9"
            placeholder="Search by owner/name"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </div>
        <button className="btn-secondary" type="submit">
          Search
        </button>
      </form>

      {repos.loading && !repos.data ? (
        <Loading label="Loading repositories" />
      ) : repos.error ? (
        <ErrorState error={repos.error} onRetry={repos.reload} />
      ) : repos.data && repos.data.data.length === 0 ? (
        <Empty title={query ? "No repository matches that search" : "No repositories yet"}>
          {!query && "Install the Ido GitHub App on a repository; it appears here as soon as GitHub confirms the installation."}
        </Empty>
      ) : (
        repos.data && (
          <>
            <ul className="grid gap-3 md:grid-cols-2">
              {repos.data.data.map((r) => (
                <li key={r.id} className="card p-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <a className="link text-base font-semibold" href={href("/pulls", { repo: r.id })}>
                      {r.fullName}
                    </a>
                    {r.demo && <span className="tag">Demo data</span>}
                    {!r.active && <span className="tag">Inactive</span>}
                  </div>
                  <p className="mt-1 text-sm">
                    <InstallStatus inst={r.installation} />
                  </p>
                  <dl className="mt-3 grid grid-cols-3 gap-2 text-sm">
                    <div>
                      <dt className="text-xs text-slate-500 dark:text-slate-400">Pull requests</dt>
                      <dd className="font-medium">{r.pullRequestCount}</dd>
                    </div>
                    <div>
                      <dt className="text-xs text-slate-500 dark:text-slate-400">Open findings</dt>
                      <dd className="font-medium">{r.openFindingCount}</dd>
                    </div>
                    <div>
                      <dt className="text-xs text-slate-500 dark:text-slate-400">Last activity</dt>
                      <dd className="font-medium">{timeAgo(r.lastActivityAt)}</dd>
                    </div>
                  </dl>
                  <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                    Installed on {r.installation.account} · default branch {r.defaultBranch}
                  </p>
                </li>
              ))}
            </ul>
            <Pager p={repos.data.pagination} onPage={setPage} />
          </>
        )
      )}

      {s && s.recentActivity.length > 0 && (
        <section aria-labelledby="recent" className="mt-8">
          <h2 id="recent" className="mb-2 text-sm font-semibold text-slate-900 dark:text-white">
            Recent reviewer activity
          </h2>
          <ul className="card divide-y divide-slate-100 dark:divide-slate-800">
            {s.recentActivity.map((e) => (
              <li key={e.id} className="flex flex-wrap items-baseline gap-x-2 px-4 py-2 text-sm">
                <span className="font-medium">{e.actor.replace(/^user:/, "")}</span>
                <span className="text-slate-600 dark:text-slate-300">{actionLabel(e.action)}</span>
                {typeof e.payload.finding === "string" && <code className="text-xs">{e.payload.finding}</code>}
                <span className="ml-auto text-xs text-slate-500 dark:text-slate-400">{timeAgo(e.occurredAt)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
