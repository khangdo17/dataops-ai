"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  fetchMe,
  login as apiLogin,
  logout as apiLogout,
  refreshSession,
  setAccessToken,
  setUnauthenticatedHandler,
  type Operator,
} from "./api";

export type AuthStatus = "loading" | "authenticated" | "unauthenticated";

interface AuthContextValue {
  status: AuthStatus;
  user: Operator | null;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  /** Manually rotate the session and reload /auth/me. */
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<Operator | null>(null);

  const clear = useCallback(() => {
    setAccessToken(null);
    setUser(null);
    setStatus("unauthenticated");
  }, []);

  useEffect(() => {
    setUnauthenticatedHandler(clear);
    let cancelled = false;
    // Restore session on load. refreshSession() is single-flight, so React
    // StrictMode's double effect cannot rotate the cookie twice.
    (async () => {
      try {
        await refreshSession();
        const me = await fetchMe();
        if (cancelled) return;
        setUser(me);
        setStatus("authenticated");
      } catch {
        if (!cancelled) clear();
      }
    })();
    return () => {
      cancelled = true;
      setUnauthenticatedHandler(null);
    };
  }, [clear]);

  const login = useCallback(async (email: string, password: string) => {
    await apiLogin(email, password); // throws ApiError; caller renders it
    const me = await fetchMe();
    setUser(me);
    setStatus("authenticated");
  }, []);

  const logout = useCallback(async () => {
    try {
      await apiLogout();
    } catch {
      // Local session is cleared regardless.
    }
    clear();
  }, [clear]);

  const refresh = useCallback(async () => {
    await refreshSession();
    setUser(await fetchMe());
  }, []);

  const value = useMemo(
    () => ({ status, user, login, logout, refresh }),
    [status, user, login, logout, refresh],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
