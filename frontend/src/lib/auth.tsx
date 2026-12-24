"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  fetchMe,
  isUnavailableError,
  login as apiLogin,
  pingHealth,
  logout as apiLogout,
  refreshSession,
  setAccessToken,
  setUnauthenticatedHandler,
  type Operator,
} from "./api";
import { waitForService, type WakeDeps } from "./coldstart";

/**
 * `unavailable` = the session could not be restored because the service is unreachable
 * (cold start). It is NOT `unauthenticated`: no redirect to /login, no logout.
 */
export type AuthStatus = "loading" | "authenticated" | "unauthenticated" | "unavailable";
/** `waking` = polling /healthz; `gave_up` = budget exhausted, show a Retry button. */
export type ServiceState = "ok" | "waking" | "gave_up";

interface AuthContextValue {
  status: AuthStatus;
  user: Operator | null;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  /** Manually rotate the session and reload /auth/me. */
  refresh: () => Promise<void>;
  service: ServiceState;
  /** Bumps every time the service recovered from a cold start; data hooks refetch on it. */
  epoch: number;
  /** Data hooks call this on an "unavailable" error to start the wake loop. */
  reportUnavailable: () => void;
  /** Retry button after the wake budget ran out. */
  retryWake: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({
  children,
  wake,
}: {
  children: ReactNode;
  /** Test seam: override ping/sleep/now/maxMs of the wake loop. */
  wake?: Partial<WakeDeps>;
}) {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<Operator | null>(null);
  const [service, setService] = useState<ServiceState>("ok");
  const [epoch, setEpoch] = useState(0);
  const alive = useRef(true);
  const waking = useRef(false);
  const wakeRef = useRef(wake);
  const restoreRef = useRef<() => Promise<void>>(async () => {});
  const hasUser = useRef(false);

  const clear = useCallback(() => {
    setAccessToken(null);
    setUser(null);
    setStatus("unauthenticated");
  }, []);

  const beginWake = useCallback(() => {
    if (waking.current) return;
    waking.current = true;
    setService("waking");
    void (async () => {
      const ok = await waitForService({
        ping: pingHealth,
        sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
        now: () => Date.now(),
        shouldStop: () => !alive.current,
        ...wakeRef.current,
      });
      waking.current = false;
      if (!alive.current) return;
      if (!ok) {
        setService("gave_up");
        return;
      }
      setService("ok");
      if (!hasUser.current) await restoreRef.current();
      if (alive.current) setEpoch((e) => e + 1);
    })();
  }, []);

  const restore = useCallback(async () => {
    try {
      await refreshSession();
      const me = await fetchMe();
      if (!alive.current) return;
      setUser(me);
      setStatus("authenticated");
    } catch (e) {
      if (!alive.current) return;
      if (isUnavailableError(e)) {
        setStatus("unavailable");
        beginWake();
      } else {
        clear();
      }
    }
  }, [clear, beginWake]);
  useEffect(() => {
    wakeRef.current = wake;
    restoreRef.current = restore;
    hasUser.current = user !== null;
  });

  const reportUnavailable = useCallback(() => beginWake(), [beginWake]);
  const retryWake = useCallback(() => beginWake(), [beginWake]);

  useEffect(() => {
    alive.current = true;
    setUnauthenticatedHandler(clear);
    // Restore session on load. refreshSession() is single-flight, so React
    // StrictMode's double effect cannot rotate the cookie twice.
    // The public demo is static: it must never wake the backend or its database.
    const isDemo = window.location.pathname.startsWith("/demo");
    void (async () => {
      if (isDemo) clear();
      else await restore();
    })();
    return () => {
      alive.current = false;
      waking.current = false;
      setUnauthenticatedHandler(null);
    };
  }, [clear, restore]);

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
    () => ({
      status,
      user,
      login,
      logout,
      refresh,
      service,
      epoch,
      reportUnavailable,
      retryWake,
    }),
    [status, user, login, logout, refresh, service, epoch, reportUnavailable, retryWake],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
