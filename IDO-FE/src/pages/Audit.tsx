import { useState } from "react";
import { Lock } from "lucide-react";
import { api } from "../api";
import { AuditList } from "../components/AuditList";
import { Note, PageHeader } from "../components/ui";

export function Audit() {
  const [action, setAction] = useState("");
  const [actor, setActor] = useState("");
  const [applied, setApplied] = useState({ action: "", actor: "" });
  const filtered = Boolean(applied.action || applied.actor);
  return (
    <>
      <PageHeader
        eyebrow="Accountability"
        title="Audit trail"
        description="A record of everything that happened, newest first: every webhook, every review step Ido took, and every decision a person made, with who, when and why. Filter it by action or by person."
      />
      <div className="rise mb-6">
        <Note icon={Lock} title="Why entries can never be edited">
          The audit trail is append-only: the database itself refuses to change or delete an entry, even for an Ido admin.
          So when someone asks "who dismissed this finding, and why?", the answer here is the one that was written at the
          time.
        </Note>
      </div>
      <form
        className="mb-5 flex flex-col gap-2 sm:flex-row"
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
        <div className="flex gap-2">
          <button type="submit" className="btn-secondary flex-1 justify-center">
            Filter
          </button>
          {filtered && (
            <button
              type="button"
              className="btn-ghost"
              onClick={() => {
                setAction("");
                setActor("");
                setApplied({ action: "", actor: "" });
              }}
            >
              Clear
            </button>
          )}
        </div>
      </form>
      <AuditList
        filtered={filtered}
        deps={[applied.action, applied.actor]}
        load={(page) => api.audit({ page, perPage: 50, action: applied.action, actor: applied.actor })}
      />
    </>
  );
}
