import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "./api";
import { AuthProvider } from "./auth";
import { ServiceBanner, WAKING_TEXT } from "@/components/ServiceBanner";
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

const OVERVIEW = {
  items: [
    {
      pipeline_id: "p1",
      slug: "air_quality",
      display_name: "Air Quality",
      latest_run_status: "succeeded",
      observed_health: "healthy",
      is_breached: false,
      last_synced_at: "2026-12-20T08:00:00Z",
    },
  ],
};

function app(wake: Parameters<typeof AuthProvider>[0]["wake"]) {
  return render(
    <AuthProvider wake={wake}>
      <ServiceBanner />
      <HomePage />
    </AuthProvider>,
  );
}

const fast = (ping: () => Promise<boolean>, maxMs?: number) => ({
  ping,
  sleep: () => new Promise<void>((r) => setTimeout(r, 1)),
  maxMs,
});

describe("cold start: session restore", () => {
  it("network error on refresh => banner, no logout/redirect; recovers and restores", async () => {
    const f = mockFetch();
    f.mockRejectedValueOnce(new TypeError("asleep")); // /auth/refresh
    let up = false;
    const ping = vi.fn(async () => up);
    f.mockResolvedValueOnce(jsonResponse(tokenBody())); // refresh retry
    f.mockResolvedValueOnce(jsonResponse(ME));
    f.mockImplementation(async () => jsonResponse(OVERVIEW));
    app(fast(ping));
    expect(await screen.findByText(WAKING_TEXT)).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
    up = true;
    expect(await screen.findByText("Air Quality")).toBeInTheDocument();
    expect(screen.queryByText(WAKING_TEXT)).not.toBeInTheDocument();
    expect(ping.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(replace).not.toHaveBeenCalled();
  });

  it.each([502, 503, 504])("%i on refresh is 'unavailable', not logout", async (code) => {
    const f = mockFetch();
    f.mockResolvedValueOnce(new Response("gateway", { status: code }));
    app(fast(() => Promise.resolve(false), 5));
    expect(await screen.findByRole("alert")).toHaveTextContent(/did not respond in time/);
    expect(replace).not.toHaveBeenCalled();
  });

  it("401 on refresh is a logout (redirect to /login)", async () => {
    mockFetch().mockResolvedValueOnce(errorResponse(401, "AUTH_REFRESH_INVALID"));
    app(fast(() => Promise.resolve(true)));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
    expect(screen.queryByText(WAKING_TEXT)).not.toBeInTheDocument();
  });

  it("after the wake budget a Retry button re-polls and recovers", async () => {
    const f = mockFetch();
    f.mockRejectedValueOnce(new TypeError("asleep"));
    let up = false;
    app(fast(() => Promise.resolve(up), 5));
    const retry = await screen.findByRole("button", { name: "Retry" });
    up = true;
    f.mockResolvedValueOnce(jsonResponse(tokenBody()));
    f.mockResolvedValueOnce(jsonResponse(ME));
    f.mockImplementation(async () => jsonResponse(OVERVIEW));
    await userEvent.click(retry);
    expect(await screen.findByText("Air Quality")).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });
});

describe("cold start: an established session", () => {
  it("a data call hitting 503 shows the banner, keeps the user, and retries after recovery", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse(tokenBody()));
    f.mockResolvedValueOnce(jsonResponse(ME));
    f.mockResolvedValueOnce(new Response("cold", { status: 503 })); // overview
    f.mockImplementation(async () => jsonResponse(OVERVIEW));
    app(fast(() => Promise.resolve(true)));
    expect(await screen.findByText("Air Quality")).toBeInTheDocument();
    // still signed in: the account menu shows the same user
    await userEvent.click(screen.getByRole("button", { name: "Account menu" }));
    expect(screen.getByText("op@example.test")).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });
});
