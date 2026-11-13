import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Loader2, X } from "lucide-react";
import { api, ApiError } from "../api";
import { DECISIONS } from "../glossary";
import type { Finding, ResolutionAction } from "../types";

const COPY: Record<ResolutionAction, { title: string; verb: string; placeholder: string }> = {
  RESOLVED: {
    title: "Mark as resolved",
    verb: "Resolve",
    placeholder: "How it was fixed, for example: fixed in commit 3f2a91c",
  },
  DISMISSED: {
    title: "Dismiss finding",
    verb: "Dismiss",
    placeholder: "Why it is not worth acting on, for example: input is validated upstream",
  },
  FALSE_POSITIVE: {
    title: "Mark as false positive",
    verb: "Mark false positive",
    placeholder: "Why the finding is wrong, for example: the value is a constant, not user input",
  },
  REOPENED: {
    title: "Reopen finding",
    verb: "Reopen",
    placeholder: "Why the earlier decision no longer holds",
  },
};

export const MIN_REASON = 3;
export const MAX_REASON = 1000;

export function ResolveDialog({
  finding,
  action,
  onClose,
  onDone,
}: {
  finding: Finding;
  action: ResolutionAction;
  onClose: () => void;
  onDone: (updated: Finding) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const id = useId();
  const copy = COPY[action];
  const chosen = DECISIONS.find((d) => d.action === action)!;
  const others = DECISIONS.filter((d) => d.action !== action);

  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (typeof d.showModal === "function" && !d.open) d.showModal();
    else d.setAttribute("open", "");
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const text = reason.trim();
    if (text.length < MIN_REASON) {
      setError(`A reason is required (at least ${MIN_REASON} characters).`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await api.resolve(finding.id, action, text);
      onDone(res.finding);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the decision.");
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={ref}
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-desc`}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
      className="dialog"
    >
      <form onSubmit={submit} className="space-y-5 p-6 sm:p-7" noValidate>
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <p className="eyebrow">Your decision</p>
            <h2 id={`${id}-title`} className="mt-1 text-2xl font-medium tracking-tight text-white">
              {copy.title}
            </h2>
            <p id={`${id}-desc`} className="mt-1.5 text-sm text-white/70">
              <code className="text-white/85">{finding.key}</code> · {finding.title}
            </p>
          </div>
          <button type="button" className="btn-ghost -mr-2 -mt-1 px-2" onClick={onClose} disabled={busy} aria-label="Close">
            <X aria-hidden size={18} />
          </button>
        </div>

        <div className="rounded-2xl border border-white/15 bg-white/[0.05] p-4">
          <p className="text-sm font-medium text-white">{chosen.meaning}</p>
          <p className="mt-1 text-sm text-white/70">{chosen.effect}</p>
        </div>

        <div>
          <label htmlFor={`${id}-reason`} className="block text-sm font-medium text-white">
            Reason <span aria-hidden className="text-white/60">(required)</span>
          </label>
          <textarea
            id={`${id}-reason`}
            required
            aria-required="true"
            aria-invalid={error ? true : undefined}
            aria-describedby={`${id}-count${error ? ` ${id}-error` : ""}`}
            maxLength={MAX_REASON}
            rows={4}
            className="input mt-1.5 w-full resize-y"
            placeholder={copy.placeholder}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            autoFocus
          />
          <p id={`${id}-count`} className="mt-1 text-xs text-white/60">
            {reason.length}/{MAX_REASON} · saved in the audit trail with your name and the time, and cannot be edited
            later
          </p>
          {error && (
            <p id={`${id}-error`} role="alert" className="mt-1 text-sm text-rose-300">
              {error}
            </p>
          )}
        </div>

        <details className="text-sm">
          <summary className="cursor-pointer text-white/70 hover:text-white">The other choices</summary>
          <dl className="mt-2 space-y-2">
            {others.map((d) => (
              <div key={d.action}>
                <dt className="font-medium text-white">{d.label}</dt>
                <dd className="text-white/65">
                  {d.meaning} {d.effect}
                </dd>
              </div>
            ))}
          </dl>
        </details>

        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <button type="button" className="btn-secondary justify-center" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="btn-primary justify-center" disabled={busy}>
            {busy && <Loader2 aria-hidden size={16} className="animate-spin" />}
            {copy.verb}
          </button>
        </div>
      </form>
    </dialog>
  );
}
