import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, getToken, setToken } from "./api";
import type { Me } from "./types";

interface Session {
  me: Me | null;
  checking: boolean;
  signIn: (token: string) => Promise<void>;
  signOut: () => void;
  can: (scope: "read" | "resolve" | "admin") => boolean;
}

const Ctx = createContext<Session | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [checking, setChecking] = useState<boolean>(() => Boolean(getToken()));

  useEffect(() => {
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
