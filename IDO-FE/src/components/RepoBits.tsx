import { CheckCircle2, CircleAlert, PauseCircle } from "lucide-react";
import { api } from "../api";
import { timeAgo, useAsync } from "../lib";
import type { Installation, Repository } from "../types";
import { SeverityCounts, severityDot, Term } from "./ui";

/** Webhook / installation health in one line. */
export function InstallStatus({ inst }: { inst: Installation }) {
  if (inst.status === "suspended")
    return (
      <span className="inline-flex items-center gap-1.5 text-warn">
        <PauseCircle aria-hidden size={14} /> App suspended on GitHub
      </span>
    );
  if (inst.status === "removed")
    return (
      <span className="inline-flex items-center gap-1.5 text-danger">
        <CircleAlert aria-hidden size={14} /> App removed from GitHub
      </span>
    );
  if (!inst.webhookActive)
    return (
      <span className="inline-flex items-center gap-1.5 text-warn">
        <CircleAlert aria-hidden size={14} /> Installed, no webhook event yet
      </span>
    );
  return (
    <span className="inline-flex items-center gap-1.5 text-ok">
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

/** Repositories for a filter picker: the ones with reviewed pull requests, most recently active first.
 * An older API ignores sort/withPullRequests and sends repositories alphabetically: they are
 * filtered and sorted here too, so the picker reads the same either way. */
export function useRepoOptions() {
  const res = useAsync(() => api.repositories({ sort: "activity", withPullRequests: true, perPage: 100 }), []);
  const list: Repository[] = (res.data?.data ?? [])
    .filter((r) => r.pullRequestCount > 0)
    .sort((a, b) => (b.lastActivityAt ?? "").localeCompare(a.lastActivityAt ?? "") || a.fullName.localeCompare(b.fullName));
  return list;
}

/** A repository <select>. Keeps a selected repository visible even when it is not in the list. */
export function RepoSelect({
  id,
  value,
  onChange,
  repos,
  className = "",
}: {
  id: string;
  value: string;
  onChange: (v: string) => void;
  repos: Repository[];
  className?: string;
}) {
  const known = !value || repos.some((r) => String(r.id) === value);
  return (
    <select id={id} className={`input ${className}`} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">All repositories</option>
      {!known && <option value={value}>Repository #{value}</option>}
      {repos.map((r) => (
        <option key={r.id} value={r.id}>
          {r.fullName} ({r.pullRequestCount})
        </option>
      ))}
    </select>
  );
}

/** A thin stacked bar of open findings per severity, with the numbers beside it in words. */
export function SeverityBar({ counts }: { counts: Record<string, number> | undefined }) {
  const order = ["critical", "high", "medium", "low"];
  const total = order.reduce((n, s) => n + (counts?.[s] ?? 0), 0);
  if (!counts || total === 0) return null;
  return (
    <div className="flex items-center gap-2">
      <span aria-hidden className="flex h-1.5 flex-1 overflow-hidden rounded-full bg-fg/10">
        {order
          .filter((s) => (counts[s] ?? 0) > 0)
          .map((s) => (
            <span key={s} className={`block h-full ${severityDot(s)}`} style={{ width: `${(counts[s] / total) * 100}%` }} />
          ))}
      </span>
      <SeverityCounts counts={counts} />
    </div>
  );
}
