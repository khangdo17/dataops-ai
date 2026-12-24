import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "./api";
import { AuthProvider } from "./auth";
import LoginPage from "@/app/login/page";
import HomePage from "@/app/pipelines/page";
import { ME, errorResponse, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";

const replace = vi.fn();
vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => ({ replace }) }));

beforeEach(() => {
  replace.mockClear();
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

const wrap = (ui: React.ReactNode) => render(<AuthProvider>{ui}</AuthProvider>);

describe("AuthProvider session restore", () => {
  it("restores the session via /auth/refresh then /auth/me and shows role + scope", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse(tokenBody()));
    f.mockResolvedValueOnce(jsonResponse(ME));
    wrap(<HomePage />);
    await userEvent.click(await screen.findByRole("button", { name: "Account menu" }));
    expect(screen.getByText("op@example.test")).toBeInTheDocument();
    expect(screen.getByText("admin")).toBeInTheDocument();
    expect(screen.getByText("Recovery execute scope")).toBeInTheDocument();
    expect(String(f.mock.calls[0]![0])).toMatch(/\/api\/v1\/auth\/refresh$/);
    expect(String(f.mock.calls[1]![0])).toMatch(/\/api\/v1\/auth\/me$/);
    expect(replace).not.toHaveBeenCalled();
  });

  it("redirects to /login when no session can be restored", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_REFRESH_INVALID"));
    wrap(<HomePage />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
  });

  it("Refresh session button rotates and reloads me; Log out returns to /login", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse(tokenBody("t1")));
    f.mockResolvedValueOnce(jsonResponse(ME));
    wrap(<HomePage />);
    await userEvent.click(await screen.findByRole("button", { name: "Account menu" }));
    await screen.findByText("op@example.test");

    f.mockResolvedValueOnce(jsonResponse(tokenBody("t2")));
    f.mockResolvedValueOnce(jsonResponse({ ...ME, role: "viewer", recovery_execute_scope: false }));
    await userEvent.click(screen.getByRole("button", { name: "Refresh session" }));
    expect(await screen.findByText("Session refreshed.")).toBeInTheDocument();
    expect(screen.getByText("viewer")).toBeInTheDocument();

    f.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await userEvent.click(screen.getByRole("button", { name: "Log out" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
    expect(String(f.mock.lastCall![0])).toMatch(/\/auth\/logout$/);
  });
});

describe("LoginPage", () => {
  async function bootUnauthenticated() {
    const f = mockFetch();
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_REFRESH_INVALID"));
    wrap(<LoginPage />);
    await screen.findByRole("button", { name: "Sign in" });
    return f;
  }

  it("labels fields accessibly and logs in, then goes to /overview", async () => {
    const f = await bootUnauthenticated();
    f.mockResolvedValueOnce(jsonResponse(tokenBody("t")));
    f.mockResolvedValueOnce(jsonResponse(ME));
    await userEvent.type(screen.getByLabelText("Email"), "op@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "hunter2");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/overview"));
    const body = JSON.parse(String((f.mock.calls[1]![1] as RequestInit).body));
    expect(body).toEqual({ email: "op@example.test", password: "hunter2" });
  });

  it("shows a generic error on 401 and re-enables the form", async () => {
    const f = await bootUnauthenticated();
    f.mockResolvedValueOnce(errorResponse(401, "AUTH_INVALID_CREDENTIALS", "server detail"));
    await userEvent.type(screen.getByLabelText("Email"), "x@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "bad");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
    expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    expect(replace).not.toHaveBeenCalled();
  });

  it("shows the retry-after message on 429", async () => {
    const f = await bootUnauthenticated();
    f.mockResolvedValueOnce(errorResponse(429, "AUTH_RATE_LIMITED", "x", { "Retry-After": "300" }));
    await userEvent.type(screen.getByLabelText("Email"), "x@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "bad");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 300 seconds");
  });

  it("disables the form while submitting", async () => {
    const f = await bootUnauthenticated();
    let release!: (r: Response) => void;
    f.mockReturnValueOnce(new Promise<Response>((r) => (release = r)));
    await userEvent.type(screen.getByLabelText("Email"), "x@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "pw");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    const btn = await screen.findByRole("button", { name: "Signing in…" });
    expect(btn).toBeDisabled();
    expect(screen.getByLabelText("Email")).toBeDisabled();
    release(errorResponse(401, "AUTH_INVALID_CREDENTIALS"));
    await screen.findByRole("alert");
  });
});
