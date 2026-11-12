import { useState } from "react";
import { Bot, FileCode2, RotateCcw, Wrench } from "lucide-react";
import { api } from "../api";
import { formatDate, pct, STATUS_LABELS } from "../lib";
import type { Finding, Resolution, ResolutionAction } from "../types";
import { SeverityBadge, StatusBadge } from "./ui";

function SourceTag({ f }: { f: Finding }) {
  const s = f.source;
  const detail =
    s.kind === "tool"
      ? [s.ruleId && `rule ${s.ruleId}`, ...(s.cwe ?? []), s.toolVersion && `v${s.toolVersion}`]
      : [s.agentType && `${s.agentType} agent`, s.model, s.promptVersion && `prompt ${s.promptVersion}`];
  const fused = (s.contributors ?? []).length > 1;
  return (
    <span className="inline-flex flex-wrap items-center gap-1 text-xs text-slate-600 dark:text-slate-300">
      {s.kind === "tool" ? <Wrench aria-hidden size={13} /> : <Bot aria-hidden size={13} />}
      <span className="font-medium">
        {s.kind === "tool" ? "Static tool" : "Agent"}: {s.name}
      </span>
      {detail.filter(Boolean).length > 0 && <span>({detail.filter(Boolean).join(" · ")})</span>}
      {fused && <span className="w-full">Found by {s.contributors!.join(" + ")}</span>}
      {s.mergedInto && <span className="w-full">Merged into static finding {s.mergedInto}</span>}
    </span>
  );
}

function History({ findingId }: { findingId: number }) {
  const [rows, setRows] = useState<Resolution[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  return (
    <details
      className="mt-3 text-sm"
      onToggle={(e) => {
        if ((e.target as HTMLDetailsElement).open && rows === null)
          api
            .resolutions(findingId)
            .then((r) => setRows(r.data))
            .catch((x: Error) => setErr(x.message));
      }}
    >
      <summary className="cursor-pointer text-slate-700 dark:text-slate-300">Decision history</summary>
      {err && <p role="alert" className="mt-1 text-red-700 dark:text-red-300">{err}</p>}
      {rows === null && !err && <p className="mt-1 text-slate-500">Loading…</p>}
      {rows && rows.length === 0 && <p className="mt-1 text-slate-500">No human decisions yet.</p>}
      {rows && rows.length > 0 && (
        <ol className="mt-2 space-y-1 border-l border-slate-200 pl-3 dark:border-slate-700">
          {rows.map((r) => (
            <li key={r.id}>
              <span className="font-medium">{STATUS_LABELS[r.resolution] ?? r.resolution.toLowerCase()}</span> by{" "}
              {r.resolvedBy.replace(/^user:/, "")} via {r.via === "pr_comment" ? "PR comment" : "dashboard/API"} ·{" "}
              <time dateTime={r.createdAt ?? undefined}>{formatDate(r.createdAt)}</time>
              <p className="text-slate-600 dark:text-slate-400">“{r.reason}”</p>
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
  return (
    <article
      aria-labelledby={`f-${f.id}`}
      className={`card p-4 ${rejected ? "border-dashed opacity-90" : ""}`}
    >
      <header className="flex flex-wrap items-center gap-2">
        <SeverityBadge severity={f.severity} />
        <span className="tag capitalize">{f.category}</span>
        <code className="text-xs text-slate-500 dark:text-slate-400">{f.key}</code>
        <span className="ml-auto">
          {rejected ? (
            <span className="text-xs font-medium text-slate-600 dark:text-slate-400">Rejected by gate (not posted)</span>
          ) : (
            <StatusBadge status={f.status} />
          )}
        </span>
      </header>
      <h3 id={`f-${f.id}`} className="mt-2 font-semibold text-slate-900 dark:text-white">
        {f.title}
      </h3>
      <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-600 dark:text-slate-300">
        <span className="inline-flex items-center gap-1">
          <FileCode2 aria-hidden size={13} />
          <code className="break-all">
            {f.filePath}:{f.lineStart}
            {f.lineEnd !== f.lineStart ? `-${f.lineEnd}` : ""}
          </code>
        </span>
        <SourceTag f={f} />
        <span>confidence {pct(f.confidence)}</span>
      </p>

      <p className="mt-3 text-sm leading-relaxed text-slate-800 dark:text-slate-200">{f.explanation}</p>

      {f.evidence.quotes.length > 0 && (
        <div className="mt-3">
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
            Evidence from the diff {f.evidence.hunkHeader && <code className="normal-case">{f.evidence.hunkHeader}</code>}
          </p>
          <pre className="code mt-1">{f.evidence.quotes.join("\n")}</pre>
        </div>
      )}

      {(f.evidence.verifier?.verdict || f.evidence.staticSignals.length > 0) && (
        <ul className="mt-2 space-y-0.5 text-xs text-slate-600 dark:text-slate-300">
          {f.evidence.verifier?.verdict && (
            <li>
              Verifier: <span className="font-medium">{f.evidence.verifier.verdict.toLowerCase()}</span>
              {f.evidence.verifier.justification && ` — ${f.evidence.verifier.justification}`}
            </li>
          )}
          {f.evidence.staticSignals.length > 0 && (
            <li>Static signals: {f.evidence.staticSignals.map(String).join(", ")}</li>
          )}
        </ul>
      )}

      {f.suggestedFix && (
        <div className="mt-3">
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">Suggested fix</p>
          <pre className="code mt-1">{f.suggestedFix}</pre>
        </div>
      )}

      {rejected && f.gateReason && (
        <p className="mt-3 text-sm text-slate-700 dark:text-slate-300">
          <span className="font-medium">Why it was not posted:</span> {f.gateReason}
        </p>
      )}

      <details className="mt-3 text-sm">
        <summary className="cursor-pointer text-slate-700 dark:text-slate-300">
          Verification gate: {f.gateChecks.length - failedChecks.length}/{f.gateChecks.length} checks passed
        </summary>
        <ul className="mt-1 grid gap-0.5 text-xs sm:grid-cols-2">
          {f.gateChecks.map((c, i) => (
            <li key={`${c.name}-${i}`}>
              <code>{c.name}</code>: <span className={c.result === "fail" ? "font-semibold text-red-700 dark:text-red-300" : ""}>{c.result}</span>
            </li>
          ))}
        </ul>
      </details>

      {f.lastResolution && (
        <p className="mt-3 rounded-md bg-slate-50 p-2 text-sm text-slate-700 dark:bg-slate-800 dark:text-slate-200">
          {STATUS_LABELS[f.lastResolution.resolution] ?? "Reopened"} by {f.lastResolution.resolvedBy.replace(/^user:/, "")}:
          “{f.lastResolution.reason}”
        </p>
      )}

      {!rejected && (
        <>
          <History findingId={f.id} />
          {canResolve && (
            <div className="mt-3 flex flex-wrap gap-2 border-t border-slate-100 pt-3 dark:border-slate-800">
              {f.status === "OPEN" ? (
                <>
                  <button type="button" className="btn-secondary" onClick={() => onAction(f, "RESOLVED")}>
                    Resolve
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
