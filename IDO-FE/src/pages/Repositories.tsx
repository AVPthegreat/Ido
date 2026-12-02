import { useEffect, useState } from "react";
import { ArrowUpRight, FolderGit2, Search } from "lucide-react";
import { api } from "../api";
import { auditActionLabel } from "../components/auditLabels";
import { InstallStatus, SeverityBar } from "../components/RepoBits";
import { Empty, ErrorState, Loading, PageHeader, Pager, Stat, Term } from "../components/ui";
import { href, navigate, pct, timeAgo, useAsync, useRoute } from "../lib";
import type { Repository, Summary } from "../types";

function DismissalByCategory({ rows }: { rows: Summary["humanDismissalRateByCategory"] }) {
  const decided = rows.filter((r) => r.dismissalRate !== null);
  if (decided.length === 0) return null;
  return (
    <section aria-labelledby="by-category" className="mt-10">
      <h2 id="by-category" className="eyebrow mb-1">
        Where reviewers disagree with Ido
      </h2>
      <p className="mb-3 text-sm text-fg/80">
        Per category, the share of decided findings that reviewers dismissed or marked false positive. A long bar is a
        category where Ido is noisy.
      </p>
      <ul className="card divide-y divide-fg/10">
        {decided.map((r) => (
          <li key={r.category} className="grid grid-cols-[7rem_1fr_3.5rem] items-center gap-3 px-4 py-3 text-sm sm:grid-cols-[10rem_1fr_4rem]">
            <span className="capitalize text-fg">{r.category}</span>
            <span aria-hidden className="h-1.5 overflow-hidden rounded-full bg-fg/10">
              <span className="block h-full rounded-full bg-fg/70" style={{ width: `${(r.dismissalRate ?? 0) * 100}%` }} />
            </span>
            <span className="text-right tabular-nums text-fg/85">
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

function RepoCard({ r }: { r: Repository }) {
  const lastReview = r.lastReviewAt ?? r.lastActivityAt;
  return (
    <li className="card card-hover flex flex-col p-5">
      <div className="flex flex-wrap items-center gap-2">
        <a className="group inline-flex items-center gap-1 text-base font-medium text-fg" href={href(`/repositories/${r.id}`)}>
          <span className="break-all underline decoration-transparent underline-offset-4 transition group-hover:decoration-fg/60">
            {r.fullName}
          </span>
          <ArrowUpRight aria-hidden size={15} className="text-fg/70 transition group-hover:text-fg" />
        </a>
        {r.demo && <span className="tag">Demo data</span>}
        {!r.active && <span className="tag">Inactive</span>}
      </div>
      <p className="mt-1.5 text-sm">
        <InstallStatus inst={r.installation} />
      </p>
      {r.pullRequestCount > 0 ? (
        <>
          <dl className="mt-4 grid grid-cols-3 gap-2 border-t border-fg/10 pt-4 text-sm">
            <div>
              <dt className="eyebrow !tracking-[0.14em]">Pull requests</dt>
              <dd className="mt-1 text-xl font-medium tabular-nums">{r.pullRequestCount}</dd>
            </div>
            <div>
              <dt className="eyebrow !tracking-[0.14em]">{r.reviewCount !== undefined ? "Reviews" : "Open findings"}</dt>
              <dd className="mt-1 text-xl font-medium tabular-nums">{r.reviewCount ?? r.openFindingCount}</dd>
            </div>
            <div>
              <dt className="eyebrow !tracking-[0.14em]">{r.lastReviewAt !== undefined ? "Last review" : "Last activity"}</dt>
              <dd className="mt-1 text-sm font-medium leading-7">{timeAgo(lastReview)}</dd>
            </div>
          </dl>
          <div className="mt-3 text-xs text-fg/80">
            {r.openBySeverity && Object.values(r.openBySeverity).some((n) => n > 0) ? (
              <>
                <p className="mb-1.5">Open findings in the latest reviews</p>
                <SeverityBar counts={r.openBySeverity} />
              </>
            ) : r.openBySeverity || r.openFindingCount === 0 ? (
              <p>No open findings.</p>
            ) : (
              <p>{r.openFindingCount} open findings.</p>
            )}
          </div>
        </>
      ) : (
        <p className="mt-4 border-t border-fg/10 pt-4 text-sm text-fg/75">
          No pull requests reviewed yet. Ido reviews the next one opened here.
        </p>
      )}
    </li>
  );
}

export function Repositories() {
  const route = useRoute();
  const query = route.query.get("q") ?? "";
  const all = route.query.get("all") === "1";
  const page = Number(route.query.get("page") ?? "1") || 1;
  const [q, setQ] = useState(query);
  useEffect(() => setQ(query), [query]);
  const go = (next: { q?: string; all?: boolean; page?: number }) =>
    navigate("/repositories", {
      q: next.q ?? query,
      all: (next.all ?? all) ? "1" : "",
      page: next.page && next.page > 1 ? next.page : "",
    });

  const summary = useAsync(() => api.summary(), []);
  const repos = useAsync(
    () => api.repositories({ q: query, sort: "activity", withPullRequests: all ? undefined : true, page, perPage: 20 }),
    [query, page, all],
  );

  const s = summary.data;
  const decided = s ? s.findings.resolved + s.findings.dismissed + s.findings.falsePositive : 0;
  // An older API ignores withPullRequests and lists every repository: then there is nothing to hide.
  const filterWorks = !all && !!repos.data && repos.data.data.every((r) => r.pullRequestCount > 0);
  const reviewedTotal = filterWorks ? repos.data!.pagination.total : null;
  const hidden = s && reviewedTotal !== null && !query ? s.repositories - reviewedTotal : null;

  return (
    <>
      <PageHeader
        eyebrow="Repositories"
        title="Repositories"
        description="The repositories where the Ido GitHub App is installed, most recently reviewed first. Open one to see its health, its pull requests and its findings."
      />

      {summary.error ? (
        <ErrorState error={summary.error} onRetry={summary.reload} />
      ) : (
        s && (
          <dl className="rise mb-8 grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat
              label="Repositories"
              value={s.repositories}
              hint={reviewedTotal !== null && !query ? `${reviewedTotal} with reviewed pull requests` : undefined}
            />
            <Stat label="Pull requests" value={s.pullRequests} />
            <Stat label="Open findings" value={s.findings.open} hint={`${s.findings.total} posted in the latest reviews`} />
            <Stat
              label={<Term k="dismissalRate" align="right">Dismissal rate</Term>}
              value={decided ? pct((s.findings.dismissed + s.findings.falsePositive) / decided) : "n/a"}
              hint={decided ? `${decided} findings decided by reviewers` : "No reviewer has decided a finding yet"}
            />
          </dl>
        )
      )}

      <form
        role="search"
        className="mb-3 flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          go({ q: q.trim(), page: 1 });
        }}
      >
        <label htmlFor="repo-search" className="sr-only">
          Search repositories
        </label>
        <div className="relative flex-1">
          <Search aria-hidden size={16} className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-fg/70" />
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

      <div className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-fg/80">
        <span>
          {all
            ? "Showing every installed repository, most recently reviewed first."
            : filterWorks
              ? "Showing repositories where Ido has reviewed at least one pull request."
              : "Most recently reviewed first."}
        </span>
        {all ? (
          <button type="button" className="link" onClick={() => go({ all: false, page: 1 })}>
            Show only repositories with reviews
          </button>
        ) : (
          filterWorks &&
          (hidden === null || hidden > 0) && (
            <button type="button" className="link" onClick={() => go({ all: true, page: 1 })}>
              {hidden ? `Show ${hidden} repositories with no reviews yet` : "Also show repositories with no reviews yet"}
            </button>
          )
        )}
      </div>

      {repos.loading && !repos.data ? (
        <Loading label="Loading repositories" />
      ) : repos.error ? (
        <ErrorState error={repos.error} onRetry={repos.reload} />
      ) : repos.data && repos.data.data.length === 0 ? (
        query ? (
          <Empty title="No repository matches that search" icon={Search}>
            Search matches the owner or the name, for example <code>acme/api</code>.
            {!all && " Repositories with no reviews yet are hidden: show them with the link above."}
          </Empty>
        ) : !s || s.repositories === 0 || all ? (
          <Empty title="No repositories yet" icon={FolderGit2}>
            Install the Ido GitHub App on a repository. It appears here as soon as GitHub confirms the installation, and
            its pull requests appear after their first review.
          </Empty>
        ) : (
          <Empty title="No reviewed pull requests yet" icon={FolderGit2}>
            The app is installed on {s.repositories} repositories, but Ido has not reviewed a pull request in any of them.
            Open a pull request in one and it appears here within a minute.
          </Empty>
        )
      ) : (
        repos.data && (
          <>
            <ul className="grid gap-3 md:grid-cols-2">
              {repos.data.data.map((r) => (
                <RepoCard key={r.id} r={r} />
              ))}
            </ul>
            <Pager p={repos.data.pagination} onPage={(p) => go({ page: p })} />
          </>
        )
      )}

      {s && <DismissalByCategory rows={s.humanDismissalRateByCategory} />}

      {s && s.recentActivity.length > 0 && (
        <section aria-labelledby="recent" className="mt-10">
          <h2 id="recent" className="eyebrow mb-1">
            Recent reviewer decisions
          </h2>
          <p className="mb-3 text-sm text-fg/80">
            The latest things people did. The full history is in the{" "}
            <a className="link" href={href("/audit")}>
              audit trail
            </a>
            .
          </p>
          <ul className="card divide-y divide-fg/10">
            {s.recentActivity.map((e) => (
              <li key={e.id} className="flex flex-wrap items-baseline gap-x-2 px-4 py-2.5 text-sm">
                <span className="font-medium text-fg">{e.actor.replace(/^user:/, "")}</span>
                <span className="text-fg/80">{auditActionLabel(e.action).toLowerCase()}</span>
                {typeof e.payload.finding === "string" && <code className="text-xs text-fg/80">{e.payload.finding}</code>}
                <span className="ml-auto text-xs text-fg/80">{timeAgo(e.occurredAt)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
