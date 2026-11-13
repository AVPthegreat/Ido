import { useState } from "react";
import { Cpu, History, User } from "lucide-react";
import { actionLabel, formatDate, useAsync } from "../lib";
import type { AuditEvent, Paged } from "../types";
import { Empty, ErrorState, Loading, Pager } from "./ui";

const SHOWN_PAYLOAD_KEYS = ["finding", "reason", "status", "via", "resolution", "previous_status", "number", "trigger"];

function payloadSummary(e: AuditEvent): string {
  return SHOWN_PAYLOAD_KEYS.filter((k) => e.payload[k] !== undefined && e.payload[k] !== null)
    .map((k) => `${k.replace("_", " ")}: ${String(e.payload[k])}`)
    .join(" · ");
}

export function AuditList({
  load,
  deps = [],
  filtered = false,
}: {
  load: (page: number) => Promise<Paged<AuditEvent>>;
  deps?: unknown[];
  filtered?: boolean;
}) {
  const [page, setPage] = useState(1);
  const res = useAsync(() => load(page), [page, ...deps]);
  if (res.loading && !res.data) return <Loading label="Loading audit trail" />;
  if (res.error) return <ErrorState error={res.error} onRetry={res.reload} />;
  if (!res.data || res.data.data.length === 0)
    return (
      <Empty title={filtered ? "No events match this filter" : "No audit events yet"} icon={History}>
        {filtered
          ? "Clear the filter, or check the spelling: actions look like finding_dismissed, actors like user:meera."
          : "Events appear here as soon as GitHub sends Ido a pull-request event, and each review step and human decision adds one."}
      </Empty>
    );
  return (
    <>
      <ol className="card divide-y divide-white/10" aria-label="Audit events, newest first">
        {res.data.data.map((e) => {
          const human = e.actor.startsWith("user:");
          const summary = payloadSummary(e);
          return (
            <li key={e.id} className="flex gap-3 px-4 py-3 text-sm sm:px-5">
              <span
                aria-hidden
                className={`mt-0.5 grid size-7 shrink-0 place-items-center rounded-full border ${
                  human ? "border-white/30 bg-white/15 text-white" : "border-white/10 bg-white/[0.04] text-white/60"
                }`}
              >
                {human ? <User size={14} /> : <Cpu size={14} />}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                  <span className={human ? "font-medium text-white" : "text-white/75"}>
                    {human ? e.actor.slice(5) : e.actor}
                    <span className="sr-only">{human ? " (person)" : " (system)"}</span>
                  </span>
                  <span className="text-white">{actionLabel(e.action)}</span>
                  <span className="text-xs text-white/60">
                    {e.entityType} {e.entityId.length > 12 ? e.entityId.slice(0, 8) : e.entityId}
                  </span>
                  <time className="ml-auto whitespace-nowrap text-xs text-white/60" dateTime={e.occurredAt ?? undefined}>
                    {formatDate(e.occurredAt)}
                  </time>
                </div>
                {summary && <p className="mt-0.5 break-words text-xs text-white/65">{summary}</p>}
              </div>
            </li>
          );
        })}
      </ol>
      <Pager p={res.data.pagination} onPage={setPage} />
    </>
  );
}
