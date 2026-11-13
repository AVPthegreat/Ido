import type { ReactNode } from "react";
import {
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  CircleDot,
  Info,
  Loader2,
  RotateCcw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { ApiError } from "../api";
import { STATE_LABELS, STATUS_LABELS } from "../lib";
import type { Pagination } from "../types";

// Severity is never shown by colour alone (spec Accessibility): icon + word.
const SEVERITY_STYLE: Record<string, { cls: string; icon: ReactNode }> = {
  critical: {
    cls: "bg-red-100 text-red-900 ring-red-300 dark:bg-red-950 dark:text-red-100 dark:ring-red-800",
    icon: <AlertOctagon aria-hidden size={14} />,
  },
  high: {
    cls: "bg-orange-100 text-orange-900 ring-orange-300 dark:bg-orange-950 dark:text-orange-100 dark:ring-orange-800",
    icon: <ShieldAlert aria-hidden size={14} />,
  },
  medium: {
    cls: "bg-amber-100 text-amber-900 ring-amber-300 dark:bg-amber-950 dark:text-amber-100 dark:ring-amber-800",
    icon: <AlertTriangle aria-hidden size={14} />,
  },
  low: {
    cls: "bg-sky-100 text-sky-900 ring-sky-300 dark:bg-sky-950 dark:text-sky-100 dark:ring-sky-800",
    icon: <Info aria-hidden size={14} />,
  },
};

export function SeverityBadge({ severity }: { severity: string }) {
  const s = SEVERITY_STYLE[severity] ?? SEVERITY_STYLE.low;
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold capitalize ring-1 ring-inset ${s.cls}`}
    >
      {s.icon}
      {severity}
    </span>
  );
}

const STATUS_STYLE: Record<string, { cls: string; icon: ReactNode }> = {
  OPEN: { cls: "text-slate-800 dark:text-slate-100", icon: <CircleDot aria-hidden size={14} /> },
  RESOLVED: {
    cls: "text-emerald-800 dark:text-emerald-300",
    icon: <CheckCircle2 aria-hidden size={14} />,
  },
  DISMISSED: { cls: "text-slate-600 dark:text-slate-400", icon: <XCircle aria-hidden size={14} /> },
  FALSE_POSITIVE: {
    cls: "text-slate-600 dark:text-slate-400",
    icon: <RotateCcw aria-hidden size={14} />,
  },
};

export function StatusBadge({ status }: { status: string }) {
  const s = STATUS_STYLE[status] ?? STATUS_STYLE.OPEN;
  return (
    <span className={`inline-flex items-center gap-1 text-xs font-medium ${s.cls}`}>
      {s.icon}
      {STATUS_LABELS[status] ?? status}
    </span>
  );
}

const STATE_TONE: Record<string, string> = {
  ANALYSIS_FAILED: "bg-red-50 text-red-800 ring-red-200 dark:bg-red-950 dark:text-red-200 dark:ring-red-900",
  RESOLVED:
    "bg-emerald-50 text-emerald-800 ring-emerald-200 dark:bg-emerald-950 dark:text-emerald-200 dark:ring-emerald-900",
  UNDER_HUMAN_REVIEW:
    "bg-indigo-50 text-indigo-800 ring-indigo-200 dark:bg-indigo-950 dark:text-indigo-200 dark:ring-indigo-900",
  COMMENTS_POSTED:
    "bg-slate-100 text-slate-800 ring-slate-200 dark:bg-slate-800 dark:text-slate-100 dark:ring-slate-700",
};

const RUNNING = new Set(["QUEUED", "STATIC_ANALYSIS_RUNNING", "AGENT_REVIEW_RUNNING", "AGGREGATING"]);

export function ReviewStateBadge({ state }: { state: string }) {
  const tone =
    STATE_TONE[state] ??
    "bg-amber-50 text-amber-900 ring-amber-200 dark:bg-amber-950 dark:text-amber-200 dark:ring-amber-900";
  return (
    <span
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${tone}`}
    >
      {RUNNING.has(state) && <Loader2 aria-hidden size={12} className="animate-spin" />}
      {state === "ANALYSIS_FAILED" && <XCircle aria-hidden size={12} />}
      {state === "RESOLVED" && <CheckCircle2 aria-hidden size={12} />}
      {STATE_LABELS[state] ?? state}
    </span>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-2 py-10 text-sm text-slate-600 dark:text-slate-300">
      <Loader2 aria-hidden size={16} className="animate-spin" />
      {label}…
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  const api = error instanceof ApiError ? error : null;
  return (
    <div
      role="alert"
      className="my-6 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-900 dark:border-red-900 dark:bg-red-950 dark:text-red-100"
    >
      <p className="font-semibold">{api?.status === 403 ? "Not allowed" : "Something went wrong"}</p>
      <p className="mt-1">{error.message}</p>
      {api?.requestId && (
        <p className="mt-1 text-xs opacity-80">
          Reference: <code>{api.requestId}</code>
        </p>
      )}
      {onRetry && (
        <button type="button" onClick={onRetry} className="btn-secondary mt-3">
          Try again
        </button>
      )}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="my-6 rounded-lg border border-dashed border-slate-300 p-8 text-center dark:border-slate-700">
      <p className="font-medium text-slate-900 dark:text-slate-100">{title}</p>
      {children && <div className="mt-1 text-sm text-slate-600 dark:text-slate-400">{children}</div>}
    </div>
  );
}

export function Pager({ p, onPage }: { p: Pagination; onPage: (page: number) => void }) {
  if (p.totalPages <= 1) return null;
  return (
    <nav aria-label="Pagination" className="mt-4 flex items-center justify-between gap-2 text-sm">
      <button
        type="button"
        className="btn-secondary"
        disabled={p.page <= 1}
        onClick={() => onPage(p.page - 1)}
      >
        <ChevronLeft aria-hidden size={16} /> Previous
      </button>
      <span className="text-slate-600 dark:text-slate-400">
        Page {p.page} of {p.totalPages} · {p.total} total
      </span>
      <button
        type="button"
        className="btn-secondary"
        disabled={p.page >= p.totalPages}
        onClick={() => onPage(p.page + 1)}
      >
        Next <ChevronRight aria-hidden size={16} />
      </button>
    </nav>
  );
}

export function PageHeader({ title, children }: { title: ReactNode; children?: ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <h1 className="text-xl font-semibold tracking-tight text-slate-900 sm:text-2xl dark:text-white">
        {title}
      </h1>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="card p-4">
      <dt className="text-xs font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
        {label}
      </dt>
      <dd className="mt-1 text-2xl font-semibold text-slate-900 dark:text-white">{value}</dd>
      {hint && <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">{hint}</p>}
    </div>
  );
}
