import { useEffect, useState, type FormEvent } from "react";
import { Backdrop } from "../components/Backdrop";
import { PaletteSwitcher } from "../components/PaletteSwitcher";
import { ArrowLeft, Github, KeyRound, Loader2, ShieldCheck, Workflow } from "lucide-react";
import { ApiError, authMethods, githubSignInUrl, githubStartHref } from "../api";
import { href, useRoute } from "../lib";
import { useSession } from "../session";

/** Fixed reasons the API's GitHub callback can send back (src/ido/api/v1/oauth.py). */
export const OAUTH_ERRORS: Record<string, string> = {
  denied: "GitHub sign-in was cancelled.",
  invalid: "That GitHub sign-in expired or was already used. Start again from this page.",
  expired: "That GitHub sign-in expired or was already used. Start again from this page.",
  github_failed: "GitHub did not finish the sign-in. Try again in a moment.",
  not_allowed:
    "Your GitHub account does not have access to this Ido. Ask your Ido administrator to add your GitHub login.",
  account_mismatch:
    "This GitHub login is linked to a different GitHub account in Ido. Ask your Ido administrator.",
  not_linked:
    "Your Ido account is not linked to a GitHub account yet. Ask your Ido administrator to link your GitHub account.",
  other_tab: "That GitHub sign-in was started in another tab or browser. Start again from this page.",
};

export function SignIn() {
  const { signIn } = useSession();
  const route = useRoute();
  const [token, setTokenValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [githubHref, setGithubHref] = useState<string | null>(null);
  const oauthReason = route.query.get("oauth_error");
  const oauthError = oauthReason ? (OAUTH_ERRORS[oauthReason] ?? OAUTH_ERRORS.github_failed) : null;

  useEffect(() => {
    let live = true;
    authMethods().then((m) => {
      if (live) setGithubHref(githubStartHref(m));
    });
    return () => {
      live = false;
    };
  }, []);

  async function startGithub() {
    if (!githubHref) return;
    setError(null);
    try {
      window.location.assign(await githubSignInUrl(githubHref));
    } catch {
      setError("This browser blocks storage for this site, which GitHub sign-in needs. Use an API key instead.");
    }
  }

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
    <main className="relative grid min-h-full place-items-center px-4 py-12">
      <Backdrop calm />
      <PaletteSwitcher className="!absolute right-4 top-4" />
      <div className="rise w-full max-w-md">
        <div className="card rounded-3xl p-7 sm:p-10">
          <p className="wordmark gradient-text text-center text-6xl font-semibold tracking-tight">Ido</p>
          <p className="eyebrow mt-3 text-center">Beyond linting. Into reasoning.</p>
          <h1 className="mt-8 text-xl font-medium text-fg">Sign in to the review dashboard</h1>
          <p className="mt-2 text-sm leading-relaxed text-fg/80">
            The dashboard is for team leads and repository owners: every repository and pull request Ido has
            reviewed, the decisions people made on its findings, and how accurate it has measured.
          </p>
          {oauthError && (
            <p id="oauth-error" role="alert" className="mt-6 text-sm text-danger">
              {oauthError}
            </p>
          )}
          {githubHref && (
            <div className="mt-6">
              <button
                type="button"
                className="btn-ghost w-full justify-center border border-fg/15 py-2.5"
                onClick={startGithub}
              >
                <Github aria-hidden size={16} /> Sign in with GitHub
              </button>
              <p className="mt-4 text-center text-xs text-fg/70">or use an API key</p>
            </div>
          )}
          <form onSubmit={submit} className={githubHref ? "mt-3 space-y-3" : "mt-6 space-y-3"} noValidate>
            <label htmlFor="api-key" className="block text-sm font-medium text-fg">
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
              aria-describedby={error ? "signin-error signin-help" : "signin-help"}
              className="input w-full font-mono"
            />
            {error && (
              <p id="signin-error" role="alert" className="text-sm text-danger">
                {error}
              </p>
            )}
            <button type="submit" className="btn-primary w-full justify-center py-2.5" disabled={busy}>
              {busy ? <Loader2 aria-hidden size={16} className="animate-spin" /> : <KeyRound aria-hidden size={16} />}
              {busy ? "Checking…" : "Sign in"}
            </button>
          </form>
          <div id="signin-help" className="mt-6 space-y-3 border-t border-fg/10 pt-5 text-xs leading-relaxed text-fg/80">
            <p className="flex gap-2">
              <KeyRound aria-hidden size={14} className="mt-0.5 shrink-0" />
              <span>
                <span className="text-fg/85">Where the key comes from:</span> your Ido administrator creates one
                for your GitHub login with <code className="text-fg/85">ido keys create &lt;login&gt;</code>. Your
                role (viewer, reviewer or admin) decides what you can do.
              </span>
            </p>
            {githubHref && (
              <p className="flex gap-2">
                <Github aria-hidden size={14} className="mt-0.5 shrink-0" />
                <span>
                  <span className="text-fg/85">With GitHub:</span> Ido reads only your GitHub login, then discards
                  GitHub&apos;s token. Your login must already be added by your Ido administrator; your role is the
                  one Ido has for you. The session ends after a few hours or when you sign out.
                </span>
              </p>
            )}
            <p className="flex gap-2">
              <ShieldCheck aria-hidden size={14} className="mt-0.5 shrink-0" />
              <span>
                <span className="text-fg/85">Where it stays:</span> only in this browser tab, and it is forgotten
                when the tab closes. It is sent to the Ido API and nowhere else.
              </span>
            </p>
          </div>
        </div>
        <nav aria-label="More" className="mt-5 flex flex-wrap justify-center gap-2 text-sm">
          <a className="btn-ghost" href="/">
            <ArrowLeft aria-hidden size={15} /> Ido home
          </a>
          <a className="btn-ghost" href={href("/how-it-works")}>
            <Workflow aria-hidden size={15} /> How Ido works
          </a>
        </nav>
      </div>
    </main>
  );
}
