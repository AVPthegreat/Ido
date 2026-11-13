import { useState } from "react";
import { api } from "../api";
import { AuditList } from "../components/AuditList";
import { PageHeader } from "../components/ui";

export function Audit() {
  const [action, setAction] = useState("");
  const [actor, setActor] = useState("");
  const [applied, setApplied] = useState({ action: "", actor: "" });
  return (
    <>
      <PageHeader title="Audit trail" />
      <p className="-mt-3 mb-4 text-sm text-slate-600 dark:text-slate-300">
        Every pipeline step and every human decision, append-only: entries cannot be edited or deleted.
      </p>
      <form
        className="mb-4 flex flex-col gap-2 sm:flex-row"
        onSubmit={(e) => {
          e.preventDefault();
          setApplied({ action: action.trim(), actor: actor.trim() });
        }}
      >
        <label className="flex-1 text-sm">
          <span className="sr-only">Action</span>
          <input
            className="input w-full"
            placeholder="Action, e.g. finding_dismissed"
            value={action}
            onChange={(e) => setAction(e.target.value)}
          />
        </label>
        <label className="flex-1 text-sm">
          <span className="sr-only">Actor</span>
          <input
            className="input w-full"
            placeholder="Actor, e.g. user:meera"
            value={actor}
            onChange={(e) => setActor(e.target.value)}
          />
        </label>
        <button type="submit" className="btn-secondary">
          Filter
        </button>
      </form>
      <AuditList
        deps={[applied.action, applied.actor]}
        load={(page) => api.audit({ page, perPage: 50, action: applied.action, actor: applied.actor })}
      />
    </>
  );
}
