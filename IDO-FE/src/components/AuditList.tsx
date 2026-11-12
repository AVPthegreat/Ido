import { useState } from "react";
import { actionLabel, formatDate, useAsync } from "../lib";
import type { AuditEvent, Paged } from "../types";
import { Empty, ErrorState, Loading, Pager } from "./ui";

const SHOWN_PAYLOAD_KEYS = ["finding", "reason", "status", "via", "resolution", "previous_status", "number", "trigger"];

function payloadSummary(e: AuditEvent): string {
  return SHOWN_PAYLOAD_KEYS.filter((k) => e.payload[k] !== undefined && e.payload[k] !== null)
    .map((k) => `${k.replace("_", " ")}: ${String(e.payload[k])}`)
    .join(" · ");
}

export function AuditList({ load, deps = [] }: { load: (page: number) => Promise<Paged<AuditEvent>>; deps?: unknown[] }) {
  const [page, setPage] = useState(1);
  const res = useAsync(() => load(page), [page, ...deps]);
  if (res.loading && !res.data) return <Loading label="Loading audit trail" />;
  if (res.error) return <ErrorState error={res.error} onRetry={res.reload} />;
  if (!res.data || res.data.data.length === 0) return <Empty title="No audit events" />;
  return (
    <>
      <ol className="card divide-y divide-slate-100 dark:divide-slate-800" aria-label="Audit events, newest first">
        {res.data.data.map((e) => {
          const human = e.actor.startsWith("user:");
          const summary = payloadSummary(e);
          return (
            <li key={e.id} className="px-4 py-2.5 text-sm">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <span className={human ? "font-semibold" : "font-medium text-slate-600 dark:text-slate-300"}>
                  {human ? e.actor.slice(5) : e.actor}
                </span>
                <span>{actionLabel(e.action)}</span>
                <span className="text-xs text-slate-500 dark:text-slate-400">
                  {e.entityType} {e.entityId.length > 12 ? e.entityId.slice(0, 8) : e.entityId}
                </span>
                <time className="ml-auto text-xs text-slate-500 dark:text-slate-400" dateTime={e.occurredAt ?? undefined}>
                  {formatDate(e.occurredAt)}
                </time>
              </div>
              {summary && <p className="mt-0.5 break-words text-xs text-slate-600 dark:text-slate-400">{summary}</p>}
            </li>
          );
        })}
      </ol>
      <Pager p={res.data.pagination} onPage={setPage} />
    </>
  );
}
