import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, getToken, setToken, takeOAuthVerifier } from "./api";
import type { Me } from "./types";

interface Session {
  me: Me | null;
  checking: boolean;
  signIn: (token: string) => Promise<void>;
  signOut: () => void;
  can: (scope: "read" | "resolve" | "admin") => boolean;
}

const Ctx = createContext<Session | null>(null);

/** The one-time code the API's GitHub callback puts in the fragment: "#/oauth?code=...". */
export function readOAuthCode(hash: string): string | null {
  const raw = hash.replace(/^#/, "");
  const [path, query = ""] = raw.split("?");
  if (path.replace(/\/+$/, "") !== "/oauth") return null;
  const code = new URLSearchParams(query).get("code");
  return code && code.length <= 200 ? code : null;
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [checking, setChecking] = useState<boolean>(
    () => Boolean(getToken()) || Boolean(readOAuthCode(window.location.hash)),
  );

  useEffect(() => {
    const code = readOAuthCode(window.location.hash);
    if (code) {
      // Take the code out of the address bar (and history) before anything else: it is single-use.
      window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#/oauth`);
      const verifier = takeOAuthVerifier();
      const existing = getToken();
      const replace =
        !existing ||
        window.confirm(
          "You are already signed in in this tab. Replace that session with the GitHub sign-in that just finished?",
        );
      if (replace) {
        if (!verifier) {
          // Not started in this tab: possibly a link someone sent (login CSRF). Never use it.
          window.location.hash = "#/signin?oauth_error=other_tab";
          setChecking(Boolean(existing));
          if (!existing) return;
        } else {
          api
            .githubExchange(code, verifier)
            .then(async (session) => {
              const who = await api.me(session.token);
              setToken(session.token);
              setMe(who);
              window.location.hash = "#/repositories";
            })
            .catch(async (e: unknown) => {
              const otherTab = e instanceof ApiError && e.message.includes("another tab");
              if (existing) {
                // the GitHub sign-in failed: keep the session this tab already had
                try {
                  setMe(await api.me(existing));
                  window.location.hash = "#/repositories";
                  return;
                } catch {
                  setToken(null);
                }
              }
              window.location.hash = `#/signin?oauth_error=${otherTab ? "other_tab" : "expired"}`;
            })
            .finally(() => setChecking(false));
          return;
        }
      } else {
        window.location.hash = "#/repositories";
      }
    }
    const token = getToken();
    if (!token) return;
    api
      .me(token)
      .then(setMe)
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 401) setToken(null);
      })
      .finally(() => setChecking(false));
  }, []);

  const signIn = useCallback(async (token: string) => {
    const who = await api.me(token.trim());
    setToken(token.trim());
    setMe(who);
  }, []);

  const signOut = useCallback(() => {
    // A GitHub session key is revoked on the server too; a pasted API key is only forgotten here.
    const token = getToken();
    if (token) api.signOut(token).catch(() => undefined);
    setToken(null);
    setMe(null);
    window.location.hash = "#/";
  }, []);

  const can = useCallback((scope: "read" | "resolve" | "admin") => !!me?.scopes.includes(scope), [me]);

  return <Ctx.Provider value={{ me, checking, signIn, signOut, can }}>{children}</Ctx.Provider>;
}

export function useSession(): Session {
  const s = useContext(Ctx);
  if (!s) throw new Error("useSession outside SessionProvider");
  return s;
}
