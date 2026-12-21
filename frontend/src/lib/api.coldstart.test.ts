import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  REQUEST_TIMEOUT_MS,
  apiRequest,
  fetchRuns,
  isUnavailableError,
  pingHealth,
  refreshSession,
  setAccessToken,
  setUnauthenticatedHandler,
  ApiError,
} from "./api";
import { errorResponse, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";

beforeEach(() => {
  setAccessToken("tok");
  setUnauthenticatedHandler(null);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("isUnavailableError", () => {
  it.each([
    [0, true],
    [502, true],
    [503, true],
    [504, true],
    [401, false],
    [403, false],
    [404, false],
    [500, false],
  ])("status %i -> %s", (status, expected) => {
    expect(isUnavailableError(new ApiError({ status, code: "X", message: "m" }))).toBe(expected);
  });
  it("is false for non-ApiErrors", () => {
    expect(isUnavailableError(new Error("x"))).toBe(false);
  });
});

describe("timeouts and network errors", () => {
  it("maps a fetch rejection to NETWORK_ERROR (status 0)", async () => {
    mockFetch().mockRejectedValueOnce(new TypeError("fail"));
    const e = await apiRequest("/metrics/overview").catch((x) => x);
    expect(e).toMatchObject({ status: 0, code: "NETWORK_ERROR" });
  });

  it("aborts after the request timeout and reports TIMEOUT", async () => {
    vi.useFakeTimers();
    const f = mockFetch();
    f.mockImplementation(
      (_u, init) =>
        new Promise((_res, rej) => {
          (init!.signal as AbortSignal).addEventListener("abort", () => rej(new DOMException("a", "AbortError")));
        }),
    );
    const p = apiRequest("/metrics/overview").catch((x) => x);
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS + 1);
    const e = await p;
    expect(e).toMatchObject({ status: 0, code: "TIMEOUT" });
    expect(isUnavailableError(e)).toBe(true);
  });
});

describe("401 vs unavailable during refresh-and-retry", () => {
  it("a 401 followed by an unreachable refresh does NOT log out", async () => {
    const handler = vi.fn();
    setUnauthenticatedHandler(handler);
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_TOKEN_EXPIRED"));
    f.mockRejectedValueOnce(new TypeError("down"));
    const e = await apiRequest("/metrics/overview").catch((x) => x);
    expect(isUnavailableError(e)).toBe(true);
    expect(handler).not.toHaveBeenCalled();
  });

  it("a 401 followed by a 503 refresh does NOT log out", async () => {
    const handler = vi.fn();
    setUnauthenticatedHandler(handler);
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_TOKEN_EXPIRED"));
    f.mockResolvedValueOnce(new Response("cold", { status: 503 }));
    const e = await apiRequest("/metrics/overview").catch((x) => x);
    expect(e).toMatchObject({ status: 503 });
    expect(handler).not.toHaveBeenCalled();
  });

  it("a 401 followed by a rejected refresh (401) logs out", async () => {
    const handler = vi.fn();
    setUnauthenticatedHandler(handler);
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_TOKEN_EXPIRED"));
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_REFRESH_INVALID"));
    await apiRequest("/metrics/overview").catch(() => undefined);
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it("an unreachable refresh keeps the in-memory token", async () => {
    mockFetch().mockRejectedValueOnce(new TypeError("down"));
    await refreshSession().catch(() => undefined);
    expect(await import("./api").then((m) => m.getAccessToken())).toBe("tok");
  });
});

describe("pingHealth", () => {
  it("is true on 200 and calls /healthz without credentials", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse({ status: "ok" }));
    expect(await pingHealth()).toBe(true);
    expect(String(f.mock.calls[0]![0])).toMatch(/\/healthz$/);
    expect((f.mock.calls[0]![1] as RequestInit).credentials).toBeUndefined();
  });
  it("is false on 503 and on network failure", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(new Response("", { status: 503 }));
    expect(await pingHealth()).toBe(false);
    f.mockRejectedValueOnce(new TypeError("x"));
    expect(await pingHealth()).toBe(false);
  });
});

describe("read endpoints", () => {
  it("builds cursor/limit/status query strings and encodes ids", async () => {
    const f = mockFetch();
    f.mockImplementation(async () => jsonResponse({ items: [], next_cursor: null }));
    await fetchRuns("air_quality", { cursor: "abc=", limit: 20, status: "failed" });
    expect(String(f.mock.calls[0]![0])).toMatch(
      /\/pipelines\/air_quality\/runs\?cursor=abc%3D&limit=20&status=failed$/,
    );
    await fetchRuns("a b");
    expect(String(f.mock.calls[1]![0])).toMatch(/\/pipelines\/a%20b\/runs$/);
  });

  it("sends the bearer token and never writes it to storage", async () => {
    const f = mockFetch();
    f.mockImplementation(async () => jsonResponse({ items: [], next_cursor: null }));
    await fetchRuns("p");
    expect(new Headers((f.mock.calls[0]![1] as RequestInit).headers as Record<string, string>).get("Authorization")).toBe(
      "Bearer tok",
    );
    expect(JSON.stringify({ ...localStorage })).not.toContain("tok");
    void tokenBody;
  });
});
