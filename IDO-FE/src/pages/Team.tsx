import { useState, type FormEvent } from "react";
import { AlertTriangle, CheckCircle2, Circle, CreditCard, Users } from "lucide-react";
import { api, ApiError } from "../api";
import { Empty, ErrorState, Loading, Note, PageHeader, Stat } from "../components/ui";
import { useAsync } from "../lib";
import type { Team, TeamList, TeamRole } from "../types";

const ROLE_TEXT: Record<TeamRole, string> = {
  member: "Member",
  student: "Student",
  instructor: "Instructor",
  admin: "Admin",
};

/** Hosts the dashboard may send the browser to for payment. Anything else is refused. */
const CHECKOUT_HOSTS = ["checkout.stripe.com", "rzp.io", "razorpay.com"];

export function safeCheckoutUrl(url: string): string | null {
  try {
    const u = new URL(url);
    if (u.protocol !== "https:") return null;
    const ok = CHECKOUT_HOSTS.some((h) => u.hostname === h || u.hostname.endsWith(`.${h}`));
    return ok ? u.toString() : null;
  } catch {
    return null;
  }
}

function money(currency: "INR" | "USD", amount: number): string {
  return currency === "INR" ? `₹${amount.toLocaleString("en-IN")}` : `$${amount}`;
}

function errText(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : "Something went wrong.";
}

/** Runs one action at a time, shows its error in the page, reloads the team after it. */
function useAction(reload: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  async function run(fn: () => Promise<string | void>) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const msg = await fn();
      if (msg) setNotice(msg);
      reload();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, notice, run };
}

function Feedback({ error, notice }: { error: string | null; notice: string | null }) {
  return (
    <>
      {error && (
        <p role="alert" className="mt-3 text-sm text-danger">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="mt-3 text-sm text-ok">
          {notice}
        </p>
      )}
    </>
  );
}

function Checklist({ team }: { team: Team }) {
  const c = team.checklist;
  const steps: [boolean, string, string][] = [
    [c.appInstalled, "GitHub App installed", "Install the Ido GitHub App on your account or organisation."],
    [c.repositoriesSelected, "Repositories selected", "Pick at least one repository in the App's settings on GitHub."],
    [c.firstReview, "First pull request reviewed", "Open a pull request in a selected repository: Ido reviews it within minutes."],
    [c.teammatesInvited, "Teammates invited", "Invite the people who review code with you (below)."],
  ];
  return (
    <section aria-labelledby="getting-started" className="card p-5">
      <h2 id="getting-started" className="eyebrow mb-3">
        Getting started {c.done ? "· all done" : ""}
      </h2>
      <ol className="space-y-3">
        {steps.map(([done, title, help]) => (
          <li key={title} className="flex gap-3">
            {done ? (
              <CheckCircle2 aria-hidden size={18} className="mt-0.5 shrink-0 text-ok" />
            ) : (
              <Circle aria-hidden size={18} className="mt-0.5 shrink-0 text-fg/50" />
            )}
            <div>
              <p className="text-sm font-medium text-fg">
                {title}
                <span className="sr-only">{done ? " (done)" : " (to do)"}</span>
              </p>
              {!done && <p className="text-sm text-fg/80">{help}</p>}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}

function PlanSection({ team, reload }: { team: Team; reload: () => void }) {
  const u = team.usage;
  const admin = team.role === "admin";
  const act = useAction(reload);
  const [currency, setCurrency] = useState<"INR" | "USD">("INR");
  const [seats, setSeats] = useState(1);
  const [newSeats, setNewSeats] = useState(u.seats);
  const teamPlan = team.billing.plans.find((p) => p.code === "team");
  const providerOk = (c: "INR" | "USD") => team.billing.providers.some((p) => p.currency === c && p.state === "ok");
  const subscribed = u.subscriptionStatus === "active" || u.subscriptionStatus === "past_due";
  const share = u.reviewLimit > 0 ? Math.min(1, u.reviewsUsed / u.reviewLimit) : 1;

  async function upgrade(e: FormEvent) {
    e.preventDefault();
    await act.run(async () => {
      const out = await api.checkout(team.id, currency, seats);
      const url = safeCheckoutUrl(out.url);
      if (!url) throw new Error("The payment page address was not recognised, so it was not opened.");
      window.location.assign(url);
    });
  }

  return (
    <section aria-labelledby="plan" className="mt-8">
      <h2 id="plan" className="eyebrow mb-3">
        Plan and usage
      </h2>
      <dl className="grid gap-3 sm:grid-cols-3">
        <Stat
          label="Plan"
          value={u.plan.name}
          hint={u.plan.perSeat ? `${u.seats} seat${u.seats === 1 ? "" : "s"}` : "No card needed"}
        />
        <div className="card p-4 sm:p-5">
          <dt className="eyebrow">Reviews this month</dt>
          <dd className="font-display mt-2 text-3xl font-semibold tracking-tight text-fg">
            {u.reviewsUsed} / {u.reviewLimit}
          </dd>
          <div
            role="progressbar"
            aria-label="Share of this month's reviews used"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(share * 100)}
            className="mt-3 h-1.5 overflow-hidden rounded-full bg-fg/10"
          >
            <span
              className={`block h-full rounded-full ${share >= 1 ? "bg-danger" : share >= 0.8 ? "bg-warn" : "bg-ok"}`}
              style={{ width: `${share * 100}%` }}
            />
          </div>
          <p className="mt-1 text-xs text-fg/80">Resets {u.resetsAt.slice(0, 10)} (UTC)</p>
        </div>
        <Stat
          label="Repositories covered"
          value={u.plan.maxRepositories === null ? "All" : String(u.plan.maxRepositories)}
          hint={u.plan.maxRepositories === null ? "Every selected repository" : "Choose which below"}
        />
      </dl>

      {!team.billing.configured ? (
        <div className="mt-4">
          <Note icon={CreditCard} title="Billing is not configured">
            Paid plans are not available on this Ido server yet. Everything else works on the Free plan; reviews
            pause (they are never charged) when the monthly limit is reached.
          </Note>
        </div>
      ) : !admin ? (
        <p className="mt-4 text-sm text-fg/80">Only a team admin can change the plan.</p>
      ) : subscribed ? (
        <div className="card mt-4 p-5">
          <p className="text-sm text-fg">
            Paid with {u.subscriptionProvider === "razorpay" ? "Razorpay" : "Stripe"}
            {u.currentPeriodEnd ? `, renews ${u.currentPeriodEnd.slice(0, 10)}` : ""}
            {u.cancelAtPeriodEnd ? " (cancelled: ends then)" : ""}.
          </p>
          <form
            className="mt-3 flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void act.run(async () => (await api.changeSeats(team.id, newSeats)).message);
            }}
          >
            <label className="text-sm text-fg/90">
              Seats
              <input
                type="number"
                min={1}
                max={500}
                value={newSeats}
                onChange={(e) => setNewSeats(Math.max(1, Number(e.target.value) || 1))}
                className="input ml-2 w-24"
              />
            </label>
            <button type="submit" className="btn-secondary" disabled={act.busy || newSeats === u.seats}>
              Change seats
            </button>
            {u.canResume && (
              <button
                type="button"
                className="btn-primary"
                disabled={act.busy}
                onClick={() =>
                  void act.run(async () => {
                    const out = await api.resumePlan(team.id);
                    if (out.url) {
                      const url = safeCheckoutUrl(out.url);
                      if (!url) throw new Error("The payment page address was not recognised, so it was not opened.");
                      window.location.assign(url);
                    }
                    return out.message;
                  })
                }
              >
                Resume subscription
              </button>
            )}
            <button
              type="button"
              className="btn-ghost text-danger"
              disabled={act.busy || u.cancelAtPeriodEnd}
              onClick={() => {
                if (window.confirm("Cancel the Team plan? It stays on until the end of the paid period, then the team moves to Free."))
                  void act.run(async () => (await api.cancelPlan(team.id)).message);
              }}
            >
              Cancel plan
            </button>
          </form>
          <p className="mt-2 text-xs text-fg/80">
            Seat changes apply from the next bill; you are never charged in the middle of a month.
          </p>
          <Feedback error={act.error} notice={act.notice} />
        </div>
      ) : (
        teamPlan && (
          <form onSubmit={upgrade} className="card mt-4 p-5" aria-labelledby="upgrade-title">
            <h3 id="upgrade-title" className="font-display text-base font-medium text-fg">
              Team plan: {teamPlan.reviewsPerMonth} reviews per seat per month, every repository
            </h3>
            <p className="mt-1 text-sm text-fg/80">
              {money("INR", teamPlan.priceInr)} per seat per month in India (UPI or card), or{" "}
              {money("USD", teamPlan.priceUsd)} per seat per month elsewhere (card). Cancel any time.
            </p>
            <div className="mt-3 flex flex-wrap items-end gap-3">
              <fieldset className="flex gap-3 text-sm text-fg/90">
                <legend className="sr-only">Currency</legend>
                {(["INR", "USD"] as const).map((c) => (
                  <label key={c} className="flex items-center gap-1">
                    <input
                      type="radio"
                      name="currency"
                      value={c}
                      checked={currency === c}
                      disabled={!providerOk(c)}
                      onChange={() => setCurrency(c)}
                    />
                    {c === "INR" ? "₹ INR (Razorpay)" : "$ USD (Stripe)"}
                    {!providerOk(c) && <span className="text-fg/60"> · not available</span>}
                  </label>
                ))}
              </fieldset>
              <label className="text-sm text-fg/90">
                Seats
                <input
                  type="number"
                  min={1}
                  max={500}
                  value={seats}
                  onChange={(e) => setSeats(Math.max(1, Number(e.target.value) || 1))}
                  className="input ml-2 w-24"
                />
              </label>
              <button type="submit" className="btn-primary" disabled={act.busy || !providerOk(currency)}>
                {act.busy ? "Opening checkout…" : `Upgrade: ${money(currency, (currency === "INR" ? teamPlan.priceInr : teamPlan.priceUsd) * seats)} / month`}
              </button>
            </div>
            {!team.billing.live && (
              <p className="mt-2 text-xs text-warn">Test mode: use the provider's test cards or UPI ids. No real money moves.</p>
            )}
            <Feedback error={act.error} notice={act.notice} />
          </form>
        )
      )}
    </section>
  );
}

function People({ team, reload }: { team: Team; reload: () => void }) {
  const admin = team.role === "admin";
  const act = useAction(reload);
  const [login, setLogin] = useState("");
  const [role, setRole] = useState<TeamRole>("member");
  const open = team.invites.filter((i) => i.status === "open");
  const toConfirm = team.invites.filter((i) => i.status === "to_confirm");
  return (
    <section aria-labelledby="people" className="mt-8">
      <h2 id="people" className="eyebrow mb-3">
        People
      </h2>
      <div className="card p-5">
        <ul className="divide-y divide-fg/10">
          {team.members.map((m) => (
            <li key={m.userId} className="flex items-center justify-between gap-3 py-2 text-sm">
              <span className="font-mono text-fg">{m.login}</span>
              <span className="flex items-center gap-3 text-fg/80">
                {ROLE_TEXT[m.role] ?? m.role}
                {admin && (
                  <button
                    type="button"
                    className="btn-ghost text-xs"
                    disabled={act.busy}
                    aria-label={`Remove ${m.login} from the team`}
                    onClick={() => {
                      if (window.confirm(`Remove ${m.login}? They lose access to this team's repositories at once.`))
                        void act.run(async () => {
                          await api.removeMember(team.id, m.userId);
                          return `${m.login} was removed.`;
                        });
                    }}
                  >
                    Remove
                  </button>
                )}
              </span>
            </li>
          ))}
        </ul>
        {admin && (
          <>
            <form
              className="mt-4 flex flex-wrap items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                const who = login.trim().replace(/^@/, "");
                if (!who) return;
                void act.run(async () => {
                  await api.invite(team.id, who, role);
                  setLogin("");
                  return `Invited ${who}. They join when they next sign in with GitHub.`;
                });
              }}
            >
              <label className="text-sm text-fg/90">
                GitHub username
                <input
                  value={login}
                  onChange={(e) => setLogin(e.target.value)}
                  maxLength={40}
                  autoComplete="off"
                  className="input ml-2 w-48"
                  placeholder="octocat"
                />
              </label>
              <label className="text-sm text-fg/90">
                Role
                <select value={role} onChange={(e) => setRole(e.target.value as TeamRole)} className="input ml-2">
                  {(Object.keys(ROLE_TEXT) as TeamRole[]).map((r) => (
                    <option key={r} value={r}>
                      {ROLE_TEXT[r]}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" className="btn-secondary" disabled={act.busy || !login.trim()}>
                Invite
              </button>
            </form>
            <p className="mt-2 text-xs text-fg/80">
              Member: sees the team's pull requests. Instructor: also the teaching view. Student: only their own pull
              requests. The invite is tied to that GitHub account itself, so it still works if they rename, and nobody else can use
              it. It expires after 14 days.
            </p>
            {toConfirm.length > 0 && (
              <div className="mt-4">
                <p className="text-sm text-fg">
                  Former members (the App was reinstalled). They come back only if you confirm:
                </p>
                <ul className="mt-1 space-y-1 text-sm">
                  {toConfirm.map((i) => (
                    <li key={i.id} className="flex items-center justify-between gap-3">
                      <span>
                        <span className="font-mono">{i.login}</span> · was {i.role}
                      </span>
                      <button
                        type="button"
                        className="btn-secondary text-xs"
                        disabled={act.busy}
                        aria-label={`Confirm ${i.login}`}
                        onClick={() =>
                          void act.run(async () => {
                            await api.confirmMember(team.id, i.id);
                            return `${i.login} is back in the team.`;
                          })
                        }
                      >
                        Confirm
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {open.length > 0 && (
              <ul className="mt-3 space-y-1 text-sm">
                {open.map((i) => (
                  <li key={i.id} className="flex items-center justify-between gap-3">
                    <span>
                      <span className="font-mono">{i.login}</span> · invited as {i.role}, until{" "}
                      {i.expiresAt?.slice(0, 10)}
                    </span>
                    <button
                      type="button"
                      className="btn-ghost text-xs"
                      disabled={act.busy}
                      onClick={() => void act.run(async () => void (await api.revokeInvite(team.id, i.id)))}
                    >
                      Revoke
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
        <Feedback error={act.error} notice={act.notice} />
      </div>
    </section>
  );
}

function Repos({ team, reload }: { team: Team; reload: () => void }) {
  const act = useAction(reload);
  const limited = team.usage.plan.maxRepositories !== null;
  const active = team.repositories.filter((r) => r.isActive);
  return (
    <section aria-labelledby="team-repos" className="mt-8">
      <h2 id="team-repos" className="eyebrow mb-3">
        Repositories
      </h2>
      {active.length === 0 ? (
        <Empty title="No repositories selected yet">
          Choose repositories in the Ido GitHub App's settings on GitHub; they appear here within a minute.
        </Empty>
      ) : (
        <div className="card p-5">
          <ul className="divide-y divide-fg/10">
            {active.map((r) => (
              <li key={r.id} className="flex items-center justify-between gap-3 py-2 text-sm">
                <span className="font-mono text-fg">{r.fullName}</span>
                {r.covered ? (
                  <span className="text-ok">Reviewed</span>
                ) : team.role === "admin" && limited ? (
                  <button
                    type="button"
                    className="btn-ghost text-xs"
                    disabled={act.busy}
                    onClick={() => void act.run(async () => void (await api.setCovered(team.id, [r.id])))}
                  >
                    Review this one instead
                  </button>
                ) : (
                  <span className="text-fg/70">Not on the {team.usage.plan.name} plan</span>
                )}
              </li>
            ))}
          </ul>
          <Feedback error={act.error} notice={act.notice} />
        </div>
      )}
    </section>
  );
}

function TeamView({ id }: { id: number }) {
  const { data, error, loading, reload } = useAsync(() => api.team(id), [id]);
  if (loading && !data) return <Loading label="Loading your team" />;
  if (error) return <ErrorState error={error} onRetry={reload} />;
  if (!data) return null;
  const u = data.usage;
  const urgent = u.paused || u.duplicateSubscription || u.state === "lapsed";
  return (
    <>
      {data.status !== "active" && (
        <div role="alert" className="card mb-4 border-l-4 !border-l-warn p-4 text-sm text-fg">
          The Ido GitHub App was uninstalled from {data.name}. Past reviews stay visible; reinstall the App to review again.
        </div>
      )}
      {u.banner && (
        <div
          role={urgent ? "alert" : "status"}
          className={`card mb-4 flex gap-2 border-l-4 p-4 text-sm text-fg ${urgent ? "!border-l-danger" : "!border-l-warn"}`}
        >
          <AlertTriangle aria-hidden size={18} className="mt-0.5 shrink-0" />
          <span>{u.banner}</span>
        </div>
      )}
      <Checklist team={data} />
      <PlanSection team={data} reload={reload} />
      <People team={data} reload={reload} />
      <Repos team={data} reload={reload} />
    </>
  );
}

export function TeamPage() {
  const { data, error, loading, reload } = useAsync<TeamList>(() => api.teams(), []);
  const [picked, setPicked] = useState<number | null>(null);
  const teams = data?.data ?? [];
  const current = teams.find((t) => t.id === picked) ?? teams[0];
  return (
    <>
      <PageHeader
        eyebrow="Team"
        title="Your team"
        description="Set up Ido for your team, invite the people you review code with, and choose a plan."
      >
        {teams.length > 1 && (
          <label className="text-sm text-fg/90">
            Team
            <select
              className="input ml-2"
              value={current?.id}
              onChange={(e) => setPicked(Number(e.target.value))}
            >
              {teams.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </label>
        )}
      </PageHeader>
      {loading && !data ? (
        <Loading label="Loading your teams" />
      ) : error ? (
        <ErrorState error={error} onRetry={reload} />
      ) : !current ? (
        <Empty title="You are not in a team yet" icon={Users}>
          {data?.selfServe
            ? "Install the Ido GitHub App on your account or organisation: you become the team's admin and it appears here. If a teammate installed it, ask them to invite your GitHub username."
            : "Teams on this Ido server are set up by its operator. Ask them to give you access."}
        </Empty>
      ) : (
        <TeamView key={current.id} id={current.id} />
      )}
    </>
  );
}
