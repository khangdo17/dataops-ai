/**
 * API client for the DataOps AI backend (frozen contract: docs/PHASE1_CONTRACT.md §4).
 *
 * - The access token lives in a module-level variable only. It is never written to
 *   localStorage / sessionStorage / document.cookie. A page reload loses it; the app
 *   restores the session via POST /auth/refresh (httpOnly cookie).
 * - Every request uses credentials: "include". Refresh/logout send X-DataOps-CSRF: 1.
 * - A 401 on an authenticated call triggers ONE single-flight refresh and ONE retry.
 */

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000"
).replace(/\/+$/, "");

const API_PREFIX = "/api/v1";

export type Role = "viewer" | "operator" | "admin";

export interface TokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
}

export interface Operator {
  id: string;
  email: string;
  role: Role;
  recovery_execute_scope: boolean;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: unknown;
  readonly requestId: string | null;
  /** Seconds, from the Retry-After header (429), if present and numeric. */
  readonly retryAfterSeconds: number | null;

  constructor(init: {
    status: number;
    code: string;
    message: string;
    details?: unknown;
    requestId?: string | null;
    retryAfterSeconds?: number | null;
  }) {
    super(init.message);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.details = init.details ?? null;
    this.requestId = init.requestId ?? null;
    this.retryAfterSeconds = init.retryAfterSeconds ?? null;
  }
}

// ---- in-memory token -------------------------------------------------------

let accessToken: string | null = null;

export function getAccessToken(): string | null {
  return accessToken;
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

// ---- unauthenticated notification -----------------------------------------

type UnauthenticatedHandler = () => void;
let onUnauthenticated: UnauthenticatedHandler | null = null;

/** The auth provider registers here to redirect to /login when refresh fails. */
export function setUnauthenticatedHandler(h: UnauthenticatedHandler | null): void {
  onUnauthenticated = h;
}

// ---- low level -------------------------------------------------------------

async function parseError(res: Response): Promise<ApiError> {
  let code = "UNKNOWN_ERROR";
  let message = `Request failed (${res.status})`;
  let details: unknown = null;
  let requestId: string | null = res.headers.get("X-Request-ID");
  try {
    const body: unknown = await res.json();
    const env = (body as { error?: Record<string, unknown> } | null)?.error;
    if (env && typeof env === "object") {
      if (typeof env.code === "string") code = env.code;
      if (typeof env.message === "string") message = env.message;
      details = env.details ?? null;
      if (typeof env.request_id === "string") requestId = env.request_id;
    }
  } catch {
    // Non-JSON body (e.g. proxy error page): keep the defaults.
  }
  const ra = Number(res.headers.get("Retry-After"));
  return new ApiError({
    status: res.status,
    code,
    message,
    details,
    requestId,
    retryAfterSeconds: Number.isFinite(ra) && ra > 0 ? ra : null,
  });
}

interface RawOptions {
  method?: string;
  body?: unknown;
  bearer?: boolean;
  csrf?: boolean;
}

async function rawRequest(path: string, opts: RawOptions = {}): Promise<Response> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.csrf) headers["X-DataOps-CSRF"] = "1";
  if (opts.bearer && accessToken) headers["Authorization"] = `Bearer ${accessToken}`;

  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}${API_PREFIX}${path}`, {
      method: opts.method ?? "GET",
      headers,
      credentials: "include",
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch {
    throw new ApiError({
      status: 0,
      code: "NETWORK_ERROR",
      message: "Could not reach the server.",
    });
  }
  if (!res.ok) throw await parseError(res);
  return res;
}

// ---- refresh (single-flight) ----------------------------------------------

let refreshInFlight: Promise<TokenResponse> | null = null;

/**
 * Exchange the refresh cookie for a new access token. Concurrent callers share one
 * request: the backend rotates the refresh token on every call, so a second parallel
 * call would present an already-rotated token and trip reuse detection.
 */
export function refreshSession(): Promise<TokenResponse> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const res = await rawRequest("/auth/refresh", { method: "POST", csrf: true });
        const tok = (await res.json()) as TokenResponse;
        setAccessToken(tok.access_token);
        return tok;
      } catch (e) {
        setAccessToken(null);
        throw e;
      }
    })().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

// ---- authenticated request -------------------------------------------------

export async function apiRequest<T>(
  path: string,
  opts: { method?: string; body?: unknown; csrf?: boolean } = {},
): Promise<T> {
  const send = () => rawRequest(path, { ...opts, bearer: true });
  let res: Response;
  try {
    res = await send();
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 401) throw e;
    try {
      await refreshSession();
    } catch {
      onUnauthenticated?.();
      throw e;
    }
    try {
      res = await send(); // exactly one retry
    } catch (e2) {
      if (e2 instanceof ApiError && e2.status === 401) {
        setAccessToken(null);
        onUnauthenticated?.();
      }
      throw e2;
    }
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

// ---- endpoints -------------------------------------------------------------

export async function login(email: string, password: string): Promise<TokenResponse> {
  const res = await rawRequest("/auth/login", {
    method: "POST",
    body: { email, password },
  });
  const tok = (await res.json()) as TokenResponse;
  setAccessToken(tok.access_token);
  return tok;
}

export async function logout(): Promise<void> {
  try {
    await apiRequest<void>("/auth/logout", { method: "POST", csrf: true });
  } finally {
    // Whatever the server said, this browser session is over.
    setAccessToken(null);
  }
}

export function fetchMe(): Promise<Operator> {
  return apiRequest<Operator>("/auth/me");
}
