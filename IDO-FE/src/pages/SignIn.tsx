import { useState, type FormEvent } from "react";
import { KeyRound, Loader2 } from "lucide-react";
import { ApiError } from "../api";
import { useSession } from "../session";

export function SignIn() {
  const { signIn } = useSession();
  const [token, setTokenValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!token.trim()) {
      setError("Paste your API key first.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await signIn(token);
      window.location.hash = "#/repositories";
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.status === 401
            ? "That key was not accepted. Check it was copied in full, and that it is not revoked or expired."
            : err.message
          : "Sign-in failed.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="grid min-h-full place-items-center bg-slate-50 px-4 py-12 dark:bg-slate-950">
      <div className="card w-full max-w-md p-6 sm:p-8">
        <div className="flex items-center gap-2">
          <span aria-hidden className="grid size-9 place-items-center rounded-lg bg-indigo-600 font-bold text-white">
            I
          </span>
          <h1 className="text-2xl font-semibold text-slate-900 dark:text-white">Sign in to Ido</h1>
        </div>
        <p className="mt-3 text-sm text-slate-600 dark:text-slate-300">
          Ido reviews pull requests with static analysis and specialised AI agents, and keeps a human
          in charge of every decision. Sign in with the API key your administrator created for you.
        </p>
        <form onSubmit={submit} className="mt-6 space-y-3" noValidate>
          <label htmlFor="api-key" className="block text-sm font-medium text-slate-800 dark:text-slate-200">
            API key
          </label>
          <input
            id="api-key"
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={token}
            onChange={(e) => setTokenValue(e.target.value)}
            placeholder="ido_xxxxxxxxxx_…"
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? "signin-error" : "signin-help"}
            className="input w-full font-mono"
          />
          <p id="signin-help" className="text-xs text-slate-500 dark:text-slate-400">
            Keys are created with <code>ido keys create &lt;login&gt;</code>. The key stays in this tab
            only and is sent to the Ido API, nowhere else.
          </p>
          {error && (
            <p id="signin-error" role="alert" className="text-sm text-red-700 dark:text-red-300">
              {error}
            </p>
          )}
          <button type="submit" className="btn-primary w-full justify-center" disabled={busy}>
            {busy ? <Loader2 aria-hidden size={16} className="animate-spin" /> : <KeyRound aria-hidden size={16} />}
            {busy ? "Checking…" : "Sign in"}
          </button>
        </form>
      </div>
    </main>
  );
}
