import { vi } from "vitest";

export function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json", ...(init.headers ?? {}) },
    ...init,
  });
}

export function errorResponse(
  status: number,
  code: string,
  message = "msg",
  headers: Record<string, string> = {},
): Response {
  return jsonResponse(
    { error: { code, message, details: null, request_id: "req-1" } },
    { status, headers },
  );
}

export const tokenBody = (t = "tok-1") => ({
  access_token: t,
  token_type: "bearer",
  expires_in: 900,
});

export const ME = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "op@example.test",
  role: "admin",
  recovery_execute_scope: true,
};

export function mockFetch() {
  const f = vi.fn<typeof fetch>();
  vi.stubGlobal("fetch", f);
  return f;
}

export function headersOf(call: unknown[]): Headers {
  const init = call[1] as RequestInit;
  return new Headers(init.headers as Record<string, string>);
}
