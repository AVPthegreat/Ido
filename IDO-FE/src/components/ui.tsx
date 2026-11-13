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
    cls: "bg-danger/15 text-danger ring-danger/40",
    dot: "bg-danger",
    icon: <AlertOctagon aria-hidden size={13} />,
  },
  high: {
    cls: "bg-high/15 text-high ring-high/40",
    dot: "bg-high",
    icon: <ShieldAlert aria-hidden size={13} />,
  },
  medium: {
    cls: "bg-warn/12 text-warn ring-warn/35",
    dot: "bg-warn",
    icon: <AlertTriangle aria-hidden size={13} />,
  },
  low: {
    cls: "bg-info/12 text-info ring-info/35",
    dot: "bg-info",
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
      className={`sev sev-${SEVERITY_STYLE[severity] ? severity : "low"}`}
    >
      {s.icon}
      {severity}
    </span>
  );
}

const STATUS_STYLE: Record<string, { cls: string; icon: ReactNode }> = {
  OPEN: { cls: "text-fg", icon: <CircleDot aria-hidden size={14} /> },
  RESOLVED: { cls: "text-ok", icon: <CheckCircle2 aria-hidden size={14} /> },
  DISMISSED: { cls: "text-fg/70", icon: <XCircle aria-hidden size={14} /> },
  FALSE_POSITIVE: { cls: "text-fg/70", icon: <RotateCcw aria-hidden size={14} /> },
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
  ANALYSIS_FAILED: "bg-danger/15 text-danger ring-danger/40",
  RESOLVED: "bg-ok/15 text-ok ring-ok/35",
  UNDER_HUMAN_REVIEW: "bg-violet/15 text-violet ring-violet/35",
  COMMENTS_POSTED: "bg-fg/[0.08] text-fg/90 ring-fg/20",
};

const RUNNING = new Set(["QUEUED", "STATIC_ANALYSIS_RUNNING", "AGENT_REVIEW_RUNNING", "AGGREGATING"]);

export function ReviewStateBadge({ state }: { state: string }) {
  const tone = STATE_TONE[state] ?? "bg-warn/12 text-warn ring-warn/35";
  return (
    <span
      className={`badge inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset ${tone}`}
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
  align?: "center" | "left" | "right";
  below?: boolean;
}) {
  const id = useId();
  const pos = `${align === "left" ? "left-0" : align === "right" ? "right-0" : "left-1/2 -translate-x-1/2"} ${below ? "top-full mt-2" : "bottom-full mb-2"}`;
  return (
    <span className="group relative inline-block">
      <span tabIndex={0} className="term" aria-describedby={id}>
        {children}
      </span>
      <span
        id={id}
        role="tooltip"
        className={`pointer-events-none absolute z-30 hidden w-64 max-w-[70vw] rounded-xl border border-fg/15 bg-pop px-3 py-2 text-left text-xs font-normal normal-case leading-relaxed tracking-normal text-fg/85 shadow-2xl group-focus-within:block group-hover:block ${pos}`}
      >
        {GLOSSARY[k]}
      </span>
    </span>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-2 py-12 text-sm text-fg/70">
      <Loader2 aria-hidden size={16} className="animate-spin" />
      {label}…
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  const api = error instanceof ApiError ? error : null;
  const network = api?.code === "NETWORK_ERROR";
  return (
    <div role="alert" className="my-6 rounded-2xl border border-danger/30 bg-danger/[0.08] p-4 text-sm text-danger">
      <p className="flex items-center gap-2 font-semibold">
        {network ? <WifiOff aria-hidden size={16} /> : <XCircle aria-hidden size={16} />}
        {api?.status === 403 ? "Not allowed" : network ? "Could not reach Ido" : "Something went wrong"}
      </p>
      <p className="mt-1 text-danger/90">{error.message}</p>
      {api?.requestId && (
        <p className="mt-1 text-xs text-danger/75">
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
        <span className="mx-auto mb-3 grid size-11 place-items-center rounded-full border border-fg/15 bg-fg/[0.05]">
          <Icon aria-hidden size={20} className="text-fg/80" />
        </span>
      )}
      <p className="font-display text-base font-medium text-fg">{title}</p>
      {children && <div className="mx-auto mt-2 max-w-md text-sm leading-relaxed text-fg/70">{children}</div>}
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
      <span className="text-center text-fg/75">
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
        <h1 className="text-3xl font-medium tracking-tight text-fg sm:text-4xl">{title}</h1>
        {description && <p className="mt-2 text-[15px] leading-relaxed text-fg/70">{description}</p>}
      </div>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

export function Stat({ label, value, hint }: { label: ReactNode; value: ReactNode; hint?: string }) {
  return (
    <div className="card p-4 sm:p-5">
      <dt className="eyebrow">{label}</dt>
      <dd className="font-display mt-2 text-3xl font-semibold tracking-tight text-fg">{value}</dd>
      {hint && <p className="mt-1 text-xs text-fg/70">{hint}</p>}
    </div>
  );
}

/** A small "what is this?" box: a heading, a sentence, and optional extra content. */
export function Note({ icon: Icon = Info, title, children }: { icon?: LucideIcon; title: string; children: ReactNode }) {
  return (
    <aside className="card flex gap-3 p-4 text-sm leading-relaxed text-fg/75">
      <Icon aria-hidden size={18} className="mt-0.5 shrink-0 text-fg/70" />
      <div className="min-w-0">
        <p className="font-medium text-fg">{title}</p>
        <div className="mt-1">{children}</div>
      </div>
    </aside>
  );
}
