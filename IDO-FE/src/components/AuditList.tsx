import { useState } from "react";
import { ChevronDown, Cpu, FolderGit2, GitPullRequest, Github, History, User } from "lucide-react";
import { formatDate, href, useAsync } from "../lib";
import type { AuditEvent, Paged } from "../types";
import { auditActionLabel } from "./auditLabels";
import { Empty, ErrorState, Loading, Pager } from "./ui";

/** Payload fields worth a glance, with plain names. */
const SHOWN_PAYLOAD: [string, string][] = [
  ["finding", "finding"],
  ["reason", "reason"],
  ["detail", "detail"],
  ["resolution", "decision"],
  ["previous_status", "was"],
  ["status", "status"],
  ["via", "via"],
  ["trigger", "why"],
  ["pipeline", "pipeline"],
  ["passed", "passed"],
  ["rejected", "rejected"],
  ["stored_findings", "findings"],
  ["inline_comments", "inline comments"],
  ["number", "PR"],
  ["event", "event"],
];

function payloadSummary(e: AuditEvent): string {
  const parts = SHOWN_PAYLOAD.filter(([k]) => {
    const v = e.payload[k];
    return v !== undefined && v !== null && v !== "" && typeof v !== "object";
  }).map(([k, label]) => `${label}: ${String(e.payload[k])}`);
  const sha = e.payload.commit_sha;
  if (typeof sha === "string") parts.push(`commit ${sha.slice(0, 7)}`);
  return parts.join(" · ");
}

function actorOf(actor: string): { name: string; kind: "person" | "ido" | "github" } {
  if (actor.startsWith("user:")) return { name: actor.slice(5), kind: "person" };
  if (actor === "github" || actor.startsWith("github")) return { name: "GitHub", kind: "github" };
  return { name: actor.startsWith("ido") ? "Ido" : actor, kind: "ido" };
}

function EventRow({ e }: { e: AuditEvent }) {
  const who = actorOf(e.actor);
  const summary = payloadSummary(e);
  const Icon = who.kind === "person" ? User : who.kind === "github" ? Github : Cpu;
  return (
    <li className="flex gap-3 px-4 py-2.5 text-sm sm:px-5">
      <span
        aria-hidden
        className={`mt-0.5 grid size-6 shrink-0 place-items-center rounded-full border ${
          who.kind === "person" ? "border-fg/30 bg-fg/15 text-fg" : "border-fg/10 bg-fg/[0.04] text-fg/75"
        }`}
      >
        <Icon size={13} />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <span className={who.kind === "person" ? "font-medium text-fg" : "text-fg/80"} title={e.actor}>
            {who.name}
            <span className="sr-only">{who.kind === "person" ? " (person)" : " (system)"}</span>
          </span>
          <span className="text-fg" title={e.action}>
            {auditActionLabel(e.action)}
          </span>
          <time className="ml-auto whitespace-nowrap text-xs text-fg/75" dateTime={e.occurredAt ?? undefined}>
            {formatDate(e.occurredAt)}
          </time>
        </div>
        {summary && <p className="mt-0.5 break-words text-xs text-fg/75">{summary}</p>}
      </div>
    </li>
  );
}

interface PRGroup {
  key: string;
  prId: number | null;
  title: string;
  number: number | null;
  events: AuditEvent[];
}
interface RepoGroup {
  key: string;
  repoId: number | null;
  name: string;
  prs: PRGroup[];
}

/** Repository → pull request → events, in the order the events arrived (newest first). */
function groupEvents(events: AuditEvent[]): RepoGroup[] {
  const repos = new Map<string, RepoGroup>();
  for (const e of events) {
    const c = e.context;
    const rk = c ? `r${c.repositoryId}` : "none";
    let rg = repos.get(rk);
    if (!rg) {
      rg = { key: rk, repoId: c?.repositoryId ?? null, name: c?.repositoryFullName ?? "Not tied to a pull request", prs: [] };
      repos.set(rk, rg);
    }
    const pk = c ? `p${c.pullRequestId}` : "none";
    let pg = rg.prs.find((p) => p.key === pk);
    if (!pg) {
      pg = { key: pk, prId: c?.pullRequestId ?? null, title: c?.pullRequestTitle ?? "", number: c?.pullRequestNumber ?? null, events: [] };
      rg.prs.push(pg);
    }
    pg.events.push(e);
  }
  // events with no repository go last
  return [...repos.values()].sort((a, b) => Number(a.key === "none") - Number(b.key === "none"));
}

function Collapsible({ head, children, defaultOpen = true }: { head: React.ReactNode; children: React.ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-sm hover:bg-fg/[0.03] sm:px-5"
      >
        <ChevronDown aria-hidden size={15} className={`shrink-0 text-fg/70 transition ${open ? "" : "-rotate-90"}`} />
        {head}
      </button>
      {open && children}
    </div>
  );
}

function GroupedEvents({ events }: { events: AuditEvent[] }) {
  return (
    <div className="space-y-4">
      {groupEvents(events).map((rg) => (
        <section key={rg.key} aria-label={rg.name} className="card overflow-hidden">
          <h3 className="flex items-center gap-2 border-b border-fg/10 px-4 py-2.5 text-sm font-medium text-fg sm:px-5">
            <FolderGit2 aria-hidden size={15} className="text-fg/70" />
            {rg.repoId !== null ? (
              <a className="link" href={href(`/repositories/${rg.repoId}`)}>
                {rg.name}
              </a>
            ) : (
              rg.name
            )}
            <span className="font-normal text-fg/70">({rg.prs.reduce((n, p) => n + p.events.length, 0)})</span>
          </h3>
          <div className="divide-y divide-fg/10">
            {rg.prs.map((pg) =>
              pg.prId === null ? (
                <ol key={pg.key} className="divide-y divide-fg/10">
                  {pg.events.map((e) => (
                    <EventRow key={e.id} e={e} />
                  ))}
                </ol>
              ) : (
                <Collapsible
                  key={pg.key}
                  head={
                    <span className="flex min-w-0 flex-1 items-center gap-2">
                      <GitPullRequest aria-hidden size={14} className="shrink-0 text-fg/70" />
                      <span className="truncate">
                        <a className="link" href={href(`/pulls/${pg.prId}`)} onClick={(ev) => ev.stopPropagation()}>
                          {pg.title || "Pull request"} #{pg.number}
                        </a>
                      </span>
                      <span className="ml-auto shrink-0 text-xs text-fg/70">{pg.events.length} events</span>
                    </span>
                  }
                >
                  <ol className="divide-y divide-fg/10 border-t border-fg/10 bg-fg/[0.02]">
                    {pg.events.map((e) => (
                      <EventRow key={e.id} e={e} />
                    ))}
                  </ol>
                </Collapsible>
              ),
            )}
          </div>
        </section>
      ))}
    </div>
  );
}

export function AuditList({
  load,
  deps = [],
  filtered = false,
  grouped = false,
  page: controlledPage,
  onPage,
}: {
  load: (page: number) => Promise<Paged<AuditEvent>>;
  deps?: unknown[];
  filtered?: boolean;
  /** Group by repository and pull request (when the API sends each event's context). */
  grouped?: boolean;
  page?: number;
  onPage?: (page: number) => void;
}) {
  const [ownPage, setOwnPage] = useState(1);
  const page = controlledPage ?? ownPage;
  const setPage = onPage ?? setOwnPage;
  const res = useAsync(() => load(page), [page, ...deps]);
  if (res.loading && !res.data) return <Loading label="Loading audit trail" />;
  if (res.error) return <ErrorState error={res.error} onRetry={res.reload} />;
  if (!res.data || res.data.data.length === 0)
    return (
      <Empty title={filtered ? "No events match these filters" : "No audit events yet"} icon={History}>
        {filtered
          ? "Loosen a filter or widen the dates."
          : "Events appear here as soon as GitHub sends Ido a pull-request event, and each review step and human decision adds one."}
      </Empty>
    );
  const events = res.data.data;
  // An older API sends no context: show the plain list.
  const hasContext = events.some((e) => e.context !== undefined);
  return (
    <>
      {grouped && hasContext ? (
        <GroupedEvents events={events} />
      ) : (
        <ol className="card divide-y divide-fg/10" aria-label="Audit events, newest first">
          {events.map((e) => (
            <EventRow key={e.id} e={e} />
          ))}
        </ol>
      )}
      <Pager p={res.data.pagination} onPage={setPage} />
    </>
  );
}
