import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import { api, ApiError } from "../api";
import type { Finding, ResolutionAction } from "../types";

const COPY: Record<ResolutionAction, { title: string; verb: string; help: string }> = {
  RESOLVED: {
    title: "Mark as resolved",
    verb: "Resolve",
    help: "The issue was real and has been fixed. Say how (for example the commit).",
  },
  DISMISSED: {
    title: "Dismiss finding",
    verb: "Dismiss",
    help: "Real but not worth acting on. Ido will not raise the same thing again on this file.",
  },
  FALSE_POSITIVE: {
    title: "Mark as false positive",
    verb: "Mark false positive",
    help: "The finding is wrong. Ido will not raise the same thing again on this file.",
  },
  REOPENED: {
    title: "Reopen finding",
    verb: "Reopen",
    help: "Undo the previous decision. Ido will raise this kind of finding again.",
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
      <form onSubmit={submit} className="space-y-4 p-5 sm:p-6" noValidate>
        <div>
          <h2 id={`${id}-title`} className="text-lg font-semibold text-slate-900 dark:text-white">
            {copy.title}
          </h2>
          <p id={`${id}-desc`} className="mt-1 text-sm text-slate-600 dark:text-slate-300">
            <code>{finding.key}</code> · {finding.title}
          </p>
        </div>
        <p className="text-sm text-slate-700 dark:text-slate-200">{copy.help}</p>
        <div>
          <label htmlFor={`${id}-reason`} className="block text-sm font-medium text-slate-800 dark:text-slate-200">
            Reason <span aria-hidden>(required)</span>
          </label>
          <textarea
            id={`${id}-reason`}
            required
            aria-required="true"
            aria-invalid={error ? true : undefined}
            aria-describedby={`${id}-count${error ? ` ${id}-error` : ""}`}
            maxLength={MAX_REASON}
            rows={4}
            className="input mt-1 w-full"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            autoFocus
          />
          <p id={`${id}-count`} className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            {reason.length}/{MAX_REASON} · stored in the audit trail with your name and the time
          </p>
          {error && (
            <p id={`${id}-error`} role="alert" className="mt-1 text-sm text-red-700 dark:text-red-300">
              {error}
            </p>
          )}
        </div>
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
