import { useId, type ReactNode } from "react";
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
  WifiOff,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { ApiError } from "../api";
import { GLOSSARY, type GlossaryKey } from "../glossary";
import { STATE_LABELS, STATUS_LABELS } from "../lib";
import type { Pagination } from "../types";

// Severity is never shown by colour alone (spec Accessibility): icon + word, tuned for dark glass.
const SEVERITY_STYLE: Record<string, { cls: string; dot: string; icon: ReactNode }> = {
  critical: {
    cls: "bg-rose-500/15 text-rose-200 ring-rose-400/40",
    dot: "bg-rose-400",
    icon: <AlertOctagon aria-hidden size={13} />,
  },
  high: {
    cls: "bg-orange-500/15 text-orange-200 ring-orange-400/40",
    dot: "bg-orange-400",
    icon: <ShieldAlert aria-hidden size={13} />,
  },
  medium: {
    cls: "bg-amber-400/12 text-amber-100 ring-amber-300/35",
    dot: "bg-amber-300",
    icon: <AlertTriangle aria-hidden size={13} />,
  },
  low: {
    cls: "bg-sky-400/12 text-sky-200 ring-sky-300/35",
    dot: "bg-sky-300",
    icon: <Info aria-hidden size={13} />,
  },
};

export function severityDot(severity: string): string {
  return (SEVERITY_STYLE[severity] ?? SEVERITY_STYLE.low).dot;
}

export function SeverityBadge({ severity }: { severity: string }) {
  const s = SEVERITY_STYLE[severity] ?? SEVERITY_STYLE.low;
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold capitalize tracking-wide ring-1 ring-inset ${s.cls}`}
    >
      {s.icon}
      {severity}
    </span>
  );
}

const STATUS_STYLE: Record<string, { cls: string; icon: ReactNode }> = {
  OPEN: { cls: "text-white", icon: <CircleDot aria-hidden size={14} /> },
  RESOLVED: { cls: "text-emerald-300", icon: <CheckCircle2 aria-hidden size={14} /> },
  DISMISSED: { cls: "text-white/70", icon: <XCircle aria-hidden size={14} /> },
  FALSE_POSITIVE: { cls: "text-white/70", icon: <RotateCcw aria-hidden size={14} /> },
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
  ANALYSIS_FAILED: "bg-rose-500/15 text-rose-200 ring-rose-400/40",
  RESOLVED: "bg-emerald-500/15 text-emerald-200 ring-emerald-400/35",
  UNDER_HUMAN_REVIEW: "bg-violet-400/15 text-violet-100 ring-violet-300/35",
  COMMENTS_POSTED: "bg-white/[0.08] text-white/90 ring-white/20",
};

const RUNNING = new Set(["QUEUED", "STATIC_ANALYSIS_RUNNING", "AGENT_REVIEW_RUNNING", "AGGREGATING"]);

export function ReviewStateBadge({ state }: { state: string }) {
  const tone = STATE_TONE[state] ?? "bg-amber-400/12 text-amber-100 ring-amber-300/35";
  return (
    <span
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset ${tone}`}
    >
      {RUNNING.has(state) && <Loader2 aria-hidden size={12} className="animate-spin" />}
      {state === "ANALYSIS_FAILED" && <XCircle aria-hidden size={12} />}
      {state === "RESOLVED" && <CheckCircle2 aria-hidden size={12} />}
      {STATE_LABELS[state] ?? state}
    </span>
  );
}

/** A term with its plain-English meaning on hover or keyboard focus (and read to screen readers). */
export function Term({
  k,
  children,
  align = "center",
  below = false,
}: {
  k: GlossaryKey;
  children: ReactNode;
  align?: "center" | "left";
  below?: boolean;
}) {
  const id = useId();
  const pos = `${align === "left" ? "left-0" : "left-1/2 -translate-x-1/2"} ${below ? "top-full mt-2" : "bottom-full mb-2"}`;
  return (
    <span className="group relative inline-block">
      <span tabIndex={0} className="term" aria-describedby={id}>
        {children}
      </span>
      <span
        id={id}
        role="tooltip"
        className={`pointer-events-none invisible absolute z-30 w-64 max-w-[70vw] rounded-xl border border-white/15 bg-[#121216] px-3 py-2 text-left text-xs font-normal normal-case leading-relaxed tracking-normal text-white/85 opacity-0 shadow-2xl transition-opacity group-focus-within:visible group-focus-within:opacity-100 group-hover:visible group-hover:opacity-100 ${pos}`}
      >
        {GLOSSARY[k]}
      </span>
    </span>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-2 py-12 text-sm text-white/70">
      <Loader2 aria-hidden size={16} className="animate-spin" />
      {label}…
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  const api = error instanceof ApiError ? error : null;
  const network = api?.code === "NETWORK_ERROR";
  return (
    <div role="alert" className="my-6 rounded-2xl border border-rose-400/30 bg-rose-500/[0.08] p-4 text-sm text-rose-50">
      <p className="flex items-center gap-2 font-semibold">
        {network ? <WifiOff aria-hidden size={16} /> : <XCircle aria-hidden size={16} />}
        {api?.status === 403 ? "Not allowed" : network ? "Could not reach Ido" : "Something went wrong"}
      </p>
      <p className="mt-1 text-rose-50/90">{error.message}</p>
      {api?.requestId && (
        <p className="mt-1 text-xs text-rose-50/75">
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

/** An empty state that teaches: what will appear here, and how to make it appear. */
export function Empty({ title, icon: Icon, children }: { title: string; icon?: LucideIcon; children?: ReactNode }) {
  return (
    <div className="card my-6 px-6 py-10 text-center">
      {Icon && (
        <span className="mx-auto mb-3 grid size-11 place-items-center rounded-full border border-white/15 bg-white/[0.05]">
          <Icon aria-hidden size={20} className="text-white/80" />
        </span>
      )}
      <p className="text-base font-medium text-white">{title}</p>
      {children && <div className="mx-auto mt-2 max-w-md text-sm leading-relaxed text-white/70">{children}</div>}
    </div>
  );
}

export function Pager({ p, onPage }: { p: Pagination; onPage: (page: number) => void }) {
  if (p.totalPages <= 1) return null;
  return (
    <nav aria-label="Pagination" className="mt-5 flex items-center justify-between gap-2 text-sm">
      <button type="button" className="btn-secondary" disabled={p.page <= 1} onClick={() => onPage(p.page - 1)}>
        <ChevronLeft aria-hidden size={16} /> Previous
      </button>
      <span className="text-center text-white/65">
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

/** Every page opens with: a small label, the title, and one plain sentence on what the page is for. */
export function PageHeader({
  eyebrow,
  title,
  description,
  children,
}: {
  eyebrow?: string;
  title: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="rise mb-7 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0 max-w-2xl">
        {eyebrow && <p className="eyebrow mb-2">{eyebrow}</p>}
        <h1 className="text-3xl font-medium tracking-tight text-white sm:text-4xl">{title}</h1>
        {description && <p className="mt-2 text-[15px] leading-relaxed text-white/70">{description}</p>}
      </div>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

export function Stat({ label, value, hint }: { label: ReactNode; value: ReactNode; hint?: string }) {
  return (
    <div className="card p-4 sm:p-5">
      <dt className="eyebrow">{label}</dt>
      <dd className="mt-2 text-3xl font-medium tracking-tight text-white">{value}</dd>
      {hint && <p className="mt-1 text-xs text-white/60">{hint}</p>}
    </div>
  );
}

/** A small "what is this?" box: a heading, a sentence, and optional extra content. */
export function Note({ icon: Icon = Info, title, children }: { icon?: LucideIcon; title: string; children: ReactNode }) {
  return (
    <aside className="card flex gap-3 p-4 text-sm leading-relaxed text-white/75">
      <Icon aria-hidden size={18} className="mt-0.5 shrink-0 text-white/70" />
      <div className="min-w-0">
        <p className="font-medium text-white">{title}</p>
        <div className="mt-1">{children}</div>
      </div>
    </aside>
  );
}
