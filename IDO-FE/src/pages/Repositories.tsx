import { useState } from "react";
import { ArrowUpRight, CheckCircle2, CircleAlert, FolderGit2, LayoutDashboard, PauseCircle, Search } from "lucide-react";
import { api } from "../api";
import { Empty, ErrorState, Loading, Note, PageHeader, Pager, Stat, Term } from "../components/ui";
import { actionLabel, href, pct, timeAgo, useAsync } from "../lib";
import type { Installation, Summary } from "../types";

function InstallStatus({ inst }: { inst: Installation }) {
  if (inst.status === "suspended")
    return (
      <span className="inline-flex items-center gap-1.5 text-amber-200">
        <PauseCircle aria-hidden size={14} /> App suspended on GitHub
      </span>
    );
  if (inst.status === "removed")
    return (
      <span className="inline-flex items-center gap-1.5 text-rose-300">
        <CircleAlert aria-hidden size={14} /> App removed from GitHub
      </span>
    );
  if (!inst.webhookActive)
    return (
      <span className="inline-flex items-center gap-1.5 text-amber-200">
        <CircleAlert aria-hidden size={14} /> Installed, no webhook event yet
      </span>
    );
  return (
    <span className="inline-flex items-center gap-1.5 text-emerald-300">
      <CheckCircle2 aria-hidden size={14} />
      <span>
        <Term k="webhook" align="left">
          Webhook active
        </Term>{" "}
        · last event {timeAgo(inst.lastEventAt)}
      </span>
    </span>
  );
}

function DismissalByCategory({ rows }: { rows: Summary["humanDismissalRateByCategory"] }) {
  const decided = rows.filter((r) => r.dismissalRate !== null);
  if (decided.length === 0) return null;
  return (
    <section aria-labelledby="by-category" className="mt-10">
      <h2 id="by-category" className="eyebrow mb-1">
        Where reviewers disagree with Ido
      </h2>
      <p className="mb-3 text-sm text-white/65">
        Per category, the share of decided findings that reviewers dismissed or marked false positive. A long bar is a
        category where Ido is noisy.
      </p>
      <ul className="card divide-y divide-white/10">
        {decided.map((r) => (
          <li key={r.category} className="grid grid-cols-[7rem_1fr_3.5rem] items-center gap-3 px-4 py-3 text-sm sm:grid-cols-[10rem_1fr_4rem]">
            <span className="capitalize text-white">{r.category}</span>
            <span aria-hidden className="h-1.5 overflow-hidden rounded-full bg-white/10">
              <span className="block h-full rounded-full bg-white/70" style={{ width: `${(r.dismissalRate ?? 0) * 100}%` }} />
            </span>
            <span className="text-right tabular-nums text-white/85">
              {pct(r.dismissalRate)}
              <span className="sr-only">
                {" "}
                of {r.dismissed + r.falsePositive + r.resolved} decided findings dismissed or false positive
              </span>
            </span>
          </li>
        ))}
      </ul>
    </section>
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
      <PageHeader
        eyebrow="Overview"
        title="Repositories"
        description="Every repository where the Ido GitHub App is installed, with its webhook health and open findings. Pick a repository to see its pull requests."
      />

      <div className="rise mb-6">
        <Note icon={LayoutDashboard} title="Why this dashboard">
          Developers get everything on the pull request itself. This dashboard is for leads and owners: an overview of
          all repositories, the decisions people made and their audit trail, and Ido's measured accuracy and cost.{" "}
          <a className="link" href={href("/how-it-works")}>
            How Ido works
          </a>
        </Note>
      </div>

      {summary.error ? (
        <ErrorState error={summary.error} onRetry={summary.reload} />
      ) : (
        s && (
          <dl className="rise mb-8 grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="Repositories" value={s.repositories} />
            <Stat label="Pull requests" value={s.pullRequests} />
            <Stat label="Open findings" value={s.findings.open} hint={`${s.findings.total} posted in the latest reviews`} />
            <Stat
              label={<Term k="dismissalRate" align="right">Dismissal rate</Term>}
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
          <Search aria-hidden size={16} className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-white/50" />
          <input
            id="repo-search"
            className="input w-full pl-10"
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
        query ? (
          <Empty title="No repository matches that search" icon={Search}>
            Search matches the owner or the name, for example <code>acme/api</code>.
          </Empty>
        ) : (
          <Empty title="No repositories yet" icon={FolderGit2}>
            Install the Ido GitHub App on a repository. It appears here as soon as GitHub confirms the installation, and
            its pull requests appear after their first review.
          </Empty>
        )
      ) : (
        repos.data && (
          <>
            <ul className="grid gap-3 md:grid-cols-2">
              {repos.data.data.map((r) => (
                <li key={r.id} className="card card-hover p-5">
                  <div className="flex flex-wrap items-center gap-2">
                    <a className="group inline-flex items-center gap-1 text-lg font-medium text-white" href={href("/pulls", { repo: r.id })}>
                      <span className="break-all underline decoration-transparent underline-offset-4 transition group-hover:decoration-white/60">
                        {r.fullName}
                      </span>
                      <ArrowUpRight aria-hidden size={16} className="text-white/60 transition group-hover:text-white" />
                    </a>
                    {r.demo && <span className="tag">Demo data</span>}
                    {!r.active && <span className="tag">Inactive</span>}
                  </div>
                  <p className="mt-1.5 text-sm">
                    <InstallStatus inst={r.installation} />
                  </p>
                  <dl className="mt-4 grid grid-cols-3 gap-2 border-t border-white/10 pt-4 text-sm">
                    <div>
                      <dt className="eyebrow !tracking-[0.14em]">Pull requests</dt>
                      <dd className="mt-1 text-xl font-medium tabular-nums">{r.pullRequestCount}</dd>
                    </div>
                    <div>
                      <dt className="eyebrow !tracking-[0.14em]">Open findings</dt>
                      <dd className="mt-1 text-xl font-medium tabular-nums">{r.openFindingCount}</dd>
                    </div>
                    <div>
                      <dt className="eyebrow !tracking-[0.14em]">Last activity</dt>
                      <dd className="mt-1 text-sm font-medium leading-7">{timeAgo(r.lastActivityAt)}</dd>
                    </div>
                  </dl>
                  <p className="mt-3 text-xs text-white/60">
                    Installed on {r.installation.account} · default branch <code>{r.defaultBranch}</code>
                  </p>
                </li>
              ))}
            </ul>
            <Pager p={repos.data.pagination} onPage={setPage} />
          </>
        )
      )}

      {s && <DismissalByCategory rows={s.humanDismissalRateByCategory} />}

      {s && s.recentActivity.length > 0 && (
        <section aria-labelledby="recent" className="mt-10">
          <h2 id="recent" className="eyebrow mb-1">
            Recent reviewer decisions
          </h2>
          <p className="mb-3 text-sm text-white/65">
            The latest things people did. The full history is in the{" "}
            <a className="link" href={href("/audit")}>
              audit trail
            </a>
            .
          </p>
          <ul className="card divide-y divide-white/10">
            {s.recentActivity.map((e) => (
              <li key={e.id} className="flex flex-wrap items-baseline gap-x-2 px-4 py-2.5 text-sm">
                <span className="font-medium text-white">{e.actor.replace(/^user:/, "")}</span>
                <span className="text-white/70">{actionLabel(e.action)}</span>
                {typeof e.payload.finding === "string" && <code className="text-xs text-white/80">{e.payload.finding}</code>}
                <span className="ml-auto text-xs text-white/60">{timeAgo(e.occurredAt)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
