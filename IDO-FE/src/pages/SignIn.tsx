import { useEffect, useState, type FormEvent } from "react";
import { useLandingTheme } from "../lp";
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
  useLandingTheme();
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
    <main className="lp lp-sign">
      <div className="lp-sign-wrap">
        <div className="lp-sign-card">
          <p className="lp-sign-logo">Ido</p>
          <p className="lp-kick" style={{ textAlign: "center", marginTop: 12 }}>
            Finds the bug. Proves it.
          </p>
          <h1>Sign in to the review dashboard</h1>
          <p style={{ marginTop: 8, lineHeight: 1.55, color: "#3d3720" }}>
            The dashboard is for team leads and repository owners: every repository and pull request Ido has
            reviewed, the decisions people made on its findings, and how accurate it has measured.
          </p>
          {oauthError && (
            <p id="oauth-error" role="alert" className="lp-err">
              {oauthError}
            </p>
          )}
          {githubHref && (
            <div style={{ marginTop: 20 }}>
              <button type="button" className="lp-btn lp-btn--paper lp-btn--block" onClick={startGithub}>
                <Github aria-hidden size={16} /> Sign in with GitHub
              </button>
              <p className="lp-or">or use an API key</p>
            </div>
          )}
          <form onSubmit={submit} style={{ marginTop: githubHref ? 4 : 20 }} noValidate>
            <label htmlFor="api-key">API key</label>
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
              className="lp-input"
            />
            {error && (
              <p id="signin-error" role="alert" className="lp-err">
                {error}
              </p>
            )}
            <button type="submit" className="lp-btn lp-btn--block" disabled={busy}>
              {busy ? <Loader2 aria-hidden size={16} className="animate-spin" /> : <KeyRound aria-hidden size={16} />}
              {busy ? "Checking…" : "Sign in"}
            </button>
          </form>
          <div id="signin-help" className="lp-help">
            <p>
              <KeyRound aria-hidden size={14} />
              <span>
                <b>Where the key comes from:</b> your Ido administrator creates one for your GitHub login with{" "}
                <code>ido keys create &lt;login&gt;</code>. Your role (viewer, reviewer or admin) decides what you can
                do.
              </span>
            </p>
            {githubHref && (
              <p>
                <Github aria-hidden size={14} />
                <span>
                  <b>With GitHub:</b> Ido reads only your GitHub login, then discards GitHub&apos;s token. Your login
                  must already be added by your Ido administrator; your role is the one Ido has for you. The session
                  ends after a few hours or when you sign out.
                </span>
              </p>
            )}
            <p>
              <ShieldCheck aria-hidden size={14} />
              <span>
                <b>Where it stays:</b> only in this browser tab, and it is forgotten when the tab closes. It is sent to
                the Ido API and nowhere else.
              </span>
            </p>
          </div>
        </div>
        <nav aria-label="More" className="lp-sign-nav">
          <a className="lp-pill" href="/">
            <ArrowLeft aria-hidden size={15} /> Ido home
          </a>
          <a className="lp-pill" href={href("/how-it-works")}>
            <Workflow aria-hidden size={15} /> How Ido works
          </a>
        </nav>
      </div>
    </main>
  );
}
