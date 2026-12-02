import { Lock } from "lucide-react";
import { api } from "../api";
import { AuditList } from "../components/AuditList";
import { AUDIT_GROUPS, auditActionLabel, auditGroupOf } from "../components/auditLabels";
import { RepoSelect, useRepoOptions } from "../components/RepoBits";
import { PageHeader } from "../components/ui";
import { navigate, useAsync, useRoute } from "../lib";
import type { AuditFacets } from "../types";

const KEYS = ["type", "who", "repo", "since", "until", "page"] as const;
type Filters = Record<(typeof KEYS)[number], string>;

/** The `action` query for a type filter: "g:<group>" (every action in a friendly group) or "a:<action>". */
function actionQuery(type: string, facets: AuditFacets | null): string | undefined {
  if (type.startsWith("a:")) return type.slice(2);
  if (type.startsWith("g:")) {
    const g = AUDIT_GROUPS.find((x) => x.key === type.slice(2));
    if (!g) return undefined;
    const actions = facets ? facets.actions.map((a) => a.action).filter((a) => auditGroupOf(a) === g) : g.known;
    return (actions.length ? actions : g.known).join(",");
  }
  return undefined;
}

export function Audit() {
  const route = useRoute();
  const f = Object.fromEntries(KEYS.map((k) => [k, route.query.get(k) ?? ""])) as Filters;
  const page = Number(f.page) || 1;
  // Facets list the real actions and their counts; an older API without them (404) just gets fixed groups.
  const facets = useAsync(() => api.auditFacets().catch(() => null), []);
  const fx = facets.data ?? null;
  const repos = useRepoOptions();
  const go = (next: Partial<Filters>) => navigate("/audit", { ...f, page: "", ...next });
  const filtered = Boolean(f.type || f.who || f.repo || f.since || f.until);
  const action = actionQuery(f.type, fx);
  const waitingForFacets = f.type.startsWith("g:") && facets.loading;

  const byGroup = AUDIT_GROUPS.map((g) => {
    const actions = (fx?.actions ?? []).filter((a) => auditGroupOf(a.action) === g).sort((a, b) => b.count - a.count);
    return { g, actions, count: actions.reduce((n, a) => n + a.count, 0) };
  });

  return (
    <>
      <PageHeader
        eyebrow="Accountability"
        title="Audit trail"
        description="The record of every action Ido and people took, which can never be edited. Newest first, grouped by repository and pull request."
      />
      <div className="rise mb-5">
        <details className="card px-4 py-3 text-sm text-fg/80">
          <summary className="flex cursor-pointer items-center gap-2 hover:text-fg">
            <Lock aria-hidden size={15} /> Why entries can never be edited
          </summary>
          <p className="mt-2 leading-relaxed">
            The audit trail is append-only: the database itself refuses to change or delete an entry, even for an Ido
            admin. So when someone asks "who dismissed this finding, and why?", the answer here is the one written at the
            time.
          </p>
        </details>
      </div>

      <form
        aria-label="Filter the audit trail"
        className="mb-4 grid gap-2 sm:grid-cols-2 lg:grid-cols-[2fr_minmax(10rem,1fr)_1.6fr_1fr_1fr_auto]"
        onSubmit={(e) => e.preventDefault()}
      >
        <label>
          <span className="sr-only">Event type</span>
          <select className="input w-full" value={f.type} onChange={(e) => go({ type: e.target.value })}>
            <option value="">Every kind of event{fx ? ` (${fx.actions.reduce((n, a) => n + a.count, 0)})` : ""}</option>
            {byGroup.map(({ g, actions, count }) =>
              fx && actions.length === 0 ? null : (
                <optgroup key={g.key} label={g.label}>
                  <option value={`g:${g.key}`}>
                    All {g.label.toLowerCase()}
                    {fx ? ` (${count})` : ""}
                  </option>
                  {actions.map((a) => (
                    <option key={a.action} value={`a:${a.action}`}>
                      {auditActionLabel(a.action)} ({a.count})
                    </option>
                  ))}
                </optgroup>
              ),
            )}
          </select>
        </label>
        <label>
          <span className="sr-only">Who</span>
          <select className="input w-full" value={f.who} onChange={(e) => go({ who: e.target.value })}>
            <option value="">People and Ido</option>
            <option value="person">People only</option>
            <option value="ido">Ido only</option>
          </select>
        </label>
        <label>
          <span className="sr-only">Repository</span>
          <RepoSelect id="audit-repo" value={f.repo} onChange={(v) => go({ repo: v })} repos={repos} className="w-full" />
        </label>
        <label className="flex items-center gap-1.5 text-xs text-fg/75">
          <span>From</span>
          <input type="date" className="input w-full" value={f.since} onChange={(e) => go({ since: e.target.value })} />
        </label>
        <label className="flex items-center gap-1.5 text-xs text-fg/75">
          <span>To</span>
          <input type="date" className="input w-full" value={f.until} onChange={(e) => go({ until: e.target.value })} />
        </label>
        {filtered && (
          <button type="button" className="btn-ghost justify-center" onClick={() => navigate("/audit")}>
            Clear
          </button>
        )}
      </form>

      {waitingForFacets ? null : (
        <AuditList
          grouped
          filtered={filtered}
          page={page}
          onPage={(p) => go({ page: String(p) })}
          deps={[action, f.who, f.repo, f.since, f.until]}
          load={(p) =>
            api.audit({
              page: p,
              perPage: 50,
              action,
              actorKind: f.who || undefined,
              repositoryId: f.repo || undefined,
              since: f.since || undefined,
              until: f.until || undefined,
            })
          }
        />
      )}
    </>
  );
}
