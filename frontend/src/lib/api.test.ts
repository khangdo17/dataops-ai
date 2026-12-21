import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  apiRequest,
  fetchMe,
  getAccessToken,
  login,
  logout,
  refreshSession,
  setAccessToken,
  setUnauthenticatedHandler,
} from "./api";
import { ME, errorResponse, headersOf, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";

beforeEach(() => {
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("error envelope", () => {
  it("parses code, message, details, request_id and Retry-After", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(
      jsonResponse(
        { error: { code: "AUTH_RATE_LIMITED", message: "slow down", details: { a: 1 }, request_id: "r9" } },
        { status: 429, headers: { "Retry-After": "120" } },
      ),
    );
    const err = await login("a@b.c", "x").catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({
      status: 429,
      code: "AUTH_RATE_LIMITED",
      message: "slow down",
      details: { a: 1 },
      requestId: "r9",
      retryAfterSeconds: 120,
    });
  });

  it("tolerates non-JSON error bodies", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(new Response("<html>bad gateway</html>", { status: 502 }));
    const err = await login("a@b.c", "x").catch((e) => e);
    expect(err).toMatchObject({ status: 502, code: "UNKNOWN_ERROR" });
  });

  it("maps network failure to NETWORK_ERROR", async () => {
    const f = mockFetch();
    f.mockRejectedValueOnce(new TypeError("fail"));
    await expect(login("a@b.c", "x")).rejects.toMatchObject({ code: "NETWORK_ERROR", status: 0 });
  });
});

describe("requests", () => {
  it("login stores token in memory, sends credentials:include and JSON body", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse(tokenBody("abc")));
    await login("a@b.c", "pw");
    const [url, init] = f.mock.calls[0]!;
    expect(String(url)).toBe("http://localhost:8000/api/v1/auth/login");
    expect((init as RequestInit).credentials).toBe("include");
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ email: "a@b.c", password: "pw" });
    expect(getAccessToken()).toBe("abc");
  });

  it("never touches localStorage, sessionStorage or document.cookie", async () => {
    const ls = vi.spyOn(Storage.prototype, "setItem");
    const cookie = vi.spyOn(document, "cookie", "set");
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse(tokenBody("abc")));
    f.mockResolvedValueOnce(jsonResponse(ME));
    await login("a@b.c", "pw");
    await fetchMe();
    expect(ls).not.toHaveBeenCalled();
    expect(cookie).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    ls.mockRestore();
    cookie.mockRestore();
  });

  it("sends bearer token on authenticated calls, but no CSRF header on GET", async () => {
    setAccessToken("tok");
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse(ME));
    await fetchMe();
    const h = headersOf(f.mock.calls[0]!);
    expect(h.get("Authorization")).toBe("Bearer tok");
    expect(h.get("X-DataOps-CSRF")).toBeNull();
  });

  it("refresh sends CSRF header and no bearer", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse(tokenBody("new")));
    await refreshSession();
    const h = headersOf(f.mock.calls[0]!);
    expect(h.get("X-DataOps-CSRF")).toBe("1");
    expect(h.get("Authorization")).toBeNull();
    expect(getAccessToken()).toBe("new");
  });

  it("logout sends bearer + CSRF, clears token, handles 204", async () => {
    setAccessToken("tok");
    const f = mockFetch();
    f.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await logout();
    const h = headersOf(f.mock.calls[0]!);
    expect(h.get("X-DataOps-CSRF")).toBe("1");
    expect(h.get("Authorization")).toBe("Bearer tok");
    expect(getAccessToken()).toBeNull();
  });

  it("logout clears the token even when the server errors", async () => {
    setAccessToken("tok");
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(500, "INTERNAL_ERROR"));
    await expect(logout()).rejects.toBeInstanceOf(ApiError);
    expect(getAccessToken()).toBeNull();
  });
});

describe("refresh single-flight and retry", () => {
  it("concurrent refreshSession calls share one request", async () => {
    const f = mockFetch();
    let release!: (r: Response) => void;
    f.mockReturnValueOnce(new Promise<Response>((res) => (release = res)));
    const a = refreshSession();
    const b = refreshSession();
    release(jsonResponse(tokenBody("t")));
    await Promise.all([a, b]);
    expect(f).toHaveBeenCalledTimes(1);
    // a later call starts a fresh request
    f.mockResolvedValueOnce(jsonResponse(tokenBody("t2")));
    await refreshSession();
    expect(f).toHaveBeenCalledTimes(2);
  });

  it("parallel 401s trigger one refresh, then each request retries once", async () => {
    setAccessToken("old");
    const f = mockFetch();
    f.mockImplementation(async (url) => {
      const u = String(url);
      if (u.endsWith("/auth/refresh")) {
        await Promise.resolve();
        return jsonResponse(tokenBody("fresh"));
      }
      const auth = new Headers(
        (f.mock.lastCall![1] as RequestInit).headers as Record<string, string>,
      ).get("Authorization");
      return auth === "Bearer fresh" ? jsonResponse({ ok: true }) : errorResponse(401, "AUTH_TOKEN_EXPIRED");
    });
    const [r1, r2] = await Promise.all([apiRequest("/x"), apiRequest("/y")]);
    expect(r1).toEqual({ ok: true });
    expect(r2).toEqual({ ok: true });
    const refreshCalls = f.mock.calls.filter((c) => String(c[0]).endsWith("/auth/refresh"));
    expect(refreshCalls).toHaveLength(1);
    expect(f).toHaveBeenCalledTimes(5); // 2 x 401 + 1 refresh + 2 retries
  });

  it("retries only once: a second 401 is surfaced and handler fires", async () => {
    setAccessToken("old");
    const handler = vi.fn();
    setUnauthenticatedHandler(handler);
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_TOKEN_INVALID"));
    f.mockResolvedValueOnce(jsonResponse(tokenBody("fresh")));
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_TOKEN_INVALID"));
    await expect(apiRequest("/x")).rejects.toMatchObject({ status: 401 });
    expect(f).toHaveBeenCalledTimes(3);
    expect(handler).toHaveBeenCalledTimes(1);
    expect(getAccessToken()).toBeNull();
  });

  it("failed refresh surfaces the original 401 and signals unauthenticated", async () => {
    setAccessToken("old");
    const handler = vi.fn();
    setUnauthenticatedHandler(handler);
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_TOKEN_EXPIRED"));
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_REFRESH_INVALID"));
    await expect(apiRequest("/x")).rejects.toMatchObject({ code: "AUTH_TOKEN_EXPIRED" });
    expect(f).toHaveBeenCalledTimes(2);
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it("does not refresh on non-401 errors", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(403, "AUTH_FORBIDDEN"));
    await expect(apiRequest("/x")).rejects.toMatchObject({ status: 403 });
    expect(f).toHaveBeenCalledTimes(1);
  });
});
