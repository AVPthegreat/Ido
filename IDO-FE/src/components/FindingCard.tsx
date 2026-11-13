import { useState } from "react";
import { Bot, CheckCircle2, FileCode2, RotateCcw, Wrench, XCircle } from "lucide-react";
import { api } from "../api";
import { formatDate, pct, STATUS_LABELS } from "../lib";
import type { Finding, Resolution, ResolutionAction } from "../types";
import { SeverityBadge, StatusBadge, Term } from "./ui";

const VERDICT_TONE: Record<string, string> = {
  CONFIRMED: "bg-emerald-500/15 text-emerald-200 ring-emerald-400/35",
  PLAUSIBLE: "bg-sky-400/12 text-sky-200 ring-sky-300/35",
  UNCERTAIN: "bg-amber-400/12 text-amber-100 ring-amber-300/35",
  REJECTED: "bg-rose-500/15 text-rose-200 ring-rose-400/40",
};

function SourceTag({ f }: { f: Finding }) {
  const s = f.source;
  const detail = (
    s.kind === "tool"
      ? [s.ruleId && `rule ${s.ruleId}`, ...(s.cwe ?? []), s.toolVersion && `v${s.toolVersion}`]
      : [s.agentType && `${s.agentType} agent`, s.model, s.promptVersion && `prompt ${s.promptVersion}`]
  ).filter(Boolean);
  const fused = (s.contributors ?? []).length > 1;
  return (
    <div className="min-w-0 text-sm">
      <p className="inline-flex items-center gap-1.5 font-medium text-white">
        {s.kind === "tool" ? <Wrench aria-hidden size={14} /> : <Bot aria-hidden size={14} />}
        <span>
          {s.kind === "tool" ? "Static tool" : "Agent"}: {s.name}
        </span>
      </p>
      {detail.length > 0 && <p className="mt-0.5 break-words text-xs text-white/65">{detail.join(" · ")}</p>}
      {fused && <p className="mt-0.5 text-xs text-white/65">Found by {s.contributors!.join(" + ")}</p>}
      {s.mergedInto && <p className="mt-0.5 text-xs text-white/65">Merged into static finding {s.mergedInto}</p>}
    </div>
  );
}

function History({ findingId }: { findingId: number }) {
  const [rows, setRows] = useState<Resolution[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  return (
    <details
      className="mt-4 text-sm"
      onToggle={(e) => {
        if ((e.target as HTMLDetailsElement).open && rows === null)
          api
            .resolutions(findingId)
            .then((r) => setRows(r.data))
            .catch((x: Error) => setErr(x.message));
      }}
    >
      <summary className="cursor-pointer text-white/75 hover:text-white">Decision history</summary>
      {err && (
        <p role="alert" className="mt-1 text-rose-300">
          {err}
        </p>
      )}
      {rows === null && !err && <p className="mt-1 text-white/60">Loading…</p>}
      {rows && rows.length === 0 && <p className="mt-1 text-white/60">No human decisions yet.</p>}
      {rows && rows.length > 0 && (
        <ol className="mt-2 space-y-2 border-l border-white/15 pl-3">
          {rows.map((r) => (
            <li key={r.id}>
              <span className="font-medium text-white">{STATUS_LABELS[r.resolution] ?? r.resolution.toLowerCase()}</span>{" "}
              <span className="text-white/70">
                by {r.resolvedBy.replace(/^user:/, "")} via {r.via === "pr_comment" ? "PR comment" : "dashboard/API"} ·{" "}
                <time dateTime={r.createdAt ?? undefined}>{formatDate(r.createdAt)}</time>
              </span>
              <p className="text-white/70">“{r.reason}”</p>
            </li>
          ))}
        </ol>
      )}
    </details>
  );
}

export function FindingCard({
  f,
  canResolve,
  onAction,
}: {
  f: Finding;
  canResolve: boolean;
  onAction: (f: Finding, action: ResolutionAction) => void;
}) {
  const rejected = f.gateStatus === "rejected";
  const failedChecks = f.gateChecks.filter((c) => c.result !== "pass");
  const verdict = f.evidence.verifier?.verdict?.toUpperCase();
  return (
    <article aria-labelledby={`f-${f.id}`} className={`card p-5 sm:p-6 ${rejected ? "opacity-80" : ""}`}>
      <header className="flex flex-wrap items-center gap-2">
        <SeverityBadge severity={f.severity} />
        <span className="tag capitalize">{f.category}</span>
        <code className="text-xs text-white/60">{f.key}</code>
        <span className="ml-auto">
          {rejected ? (
            <span className="inline-flex items-center gap-1 text-xs font-medium text-white/70">
              <XCircle aria-hidden size={14} /> Rejected by gate (not posted)
            </span>
          ) : (
            <StatusBadge status={f.status} />
          )}
        </span>
      </header>
      <h3 id={`f-${f.id}`} className="mt-3 text-lg font-medium leading-snug text-white">
        {f.title}
      </h3>
      <p className="mt-1.5 inline-flex max-w-full items-center gap-1.5 text-xs text-white/70">
        <FileCode2 aria-hidden size={13} className="shrink-0" />
        <code className="break-all">
          {f.filePath}:{f.lineStart}
          {f.lineEnd !== f.lineStart ? `-${f.lineEnd}` : ""}
        </code>
      </p>

      <dl className="mt-4 grid gap-3 rounded-xl border border-white/10 bg-white/[0.02] p-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)]">
        <div className="min-w-0">
          <dt className="eyebrow mb-1">Found by</dt>
          <dd>
            <SourceTag f={f} />
          </dd>
        </div>
        <div>
          <dt className="eyebrow mb-1">
            <Term k="confidence">Confidence</Term>
          </dt>
          <dd className="text-sm font-medium tabular-nums text-white">{pct(f.confidence)}</dd>
        </div>
        <div>
          <dt className="eyebrow mb-1">
            <Term k="verifier">Verifier</Term>
          </dt>
          <dd>
            {verdict ? (
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium capitalize ring-1 ring-inset ${VERDICT_TONE[verdict] ?? VERDICT_TONE.UNCERTAIN}`}
              >
                {verdict === "CONFIRMED" && <CheckCircle2 aria-hidden size={12} />}
                {verdict.toLowerCase()}
              </span>
            ) : (
              <span className="text-xs text-white/60">not run</span>
            )}
          </dd>
        </div>
      </dl>

      <p className="mt-4 text-[15px] leading-relaxed text-white/85">{f.explanation}</p>

      {f.evidence.quotes.length > 0 && (
        <div className="mt-4">
          <p className="eyebrow">
            Evidence from the diff{" "}
            {f.evidence.hunkHeader && <code className="normal-case tracking-normal text-white/60">{f.evidence.hunkHeader}</code>}
          </p>
          <pre className="code mt-1.5">{f.evidence.quotes.join("\n")}</pre>
        </div>
      )}

      {(f.evidence.verifier?.justification || f.evidence.staticSignals.length > 0) && (
        <ul className="mt-3 space-y-1 text-xs text-white/70">
          {f.evidence.verifier?.justification && (
            <li>
              <span className="text-white/85">Verifier's reason:</span>{" "}
              {f.evidence.verifier.justification}
            </li>
          )}
          {f.evidence.staticSignals.length > 0 && (
            <li>
              <span className="text-white/85">Static signals:</span> {f.evidence.staticSignals.map(String).join(", ")}
            </li>
          )}
        </ul>
      )}

      {f.suggestedFix && (
        <div className="mt-4">
          <p className="eyebrow">Suggested fix</p>
          <pre className="code mt-1.5">{f.suggestedFix}</pre>
        </div>
      )}

      {rejected && f.gateReason && (
        <p className="mt-4 text-sm text-white/80">
          <span className="font-medium text-white">Why it was not posted:</span> {f.gateReason}
        </p>
      )}

      <details className="mt-4 text-sm">
        <summary className="cursor-pointer text-white/75 hover:text-white">
          Verification gate: {f.gateChecks.length - failedChecks.length}/{f.gateChecks.length} checks passed
        </summary>
        <ul className="mt-2 grid gap-1 text-xs sm:grid-cols-2">
          {f.gateChecks.map((c, i) => (
            <li key={`${c.name}-${i}`} className="flex items-center gap-1.5">
              {c.result === "fail" ? (
                <XCircle aria-hidden size={12} className="text-rose-300" />
              ) : (
                <CheckCircle2 aria-hidden size={12} className="text-emerald-300" />
              )}
              <code className="text-white/80">{c.name}</code>:{" "}
              <span className={c.result === "fail" ? "font-semibold text-rose-300" : "text-white/70"}>{c.result}</span>
            </li>
          ))}
        </ul>
      </details>

      {f.lastResolution && (
        <p className="mt-4 rounded-xl border border-white/10 bg-white/[0.04] p-3 text-sm text-white/80">
          <span className="font-medium text-white">
            {STATUS_LABELS[f.lastResolution.resolution] ?? "Reopened"} by {f.lastResolution.resolvedBy.replace(/^user:/, "")}:
          </span>{" "}
          “{f.lastResolution.reason}”
        </p>
      )}

      {!rejected && (
        <>
          <History findingId={f.id} />
          {canResolve && (
            <div className="mt-4 flex flex-wrap gap-2 border-t border-white/10 pt-4">
              {f.status === "OPEN" ? (
                <>
                  <button type="button" className="btn-secondary" onClick={() => onAction(f, "RESOLVED")}>
                    <CheckCircle2 aria-hidden size={14} /> Resolve
                  </button>
                  <button type="button" className="btn-secondary" onClick={() => onAction(f, "DISMISSED")}>
                    Dismiss
                  </button>
                  <button type="button" className="btn-secondary" onClick={() => onAction(f, "FALSE_POSITIVE")}>
                    False positive
                  </button>
                </>
              ) : (
                <button type="button" className="btn-secondary" onClick={() => onAction(f, "REOPENED")}>
                  <RotateCcw aria-hidden size={14} /> Reopen
                </button>
              )}
            </div>
          )}
        </>
      )}
    </article>
  );
}
