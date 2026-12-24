import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "@/lib/api";
import { AuthProvider } from "@/lib/auth";
import { ME, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";
import IncidentsPage from "./page";

vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => ({ replace: vi.fn() }) }));
beforeEach(() => {
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => vi.unstubAllGlobals());

const inc = (id: string, over: object = {}) => ({
  id,
  pipeline_id: "p1",
  pipeline_slug: "air_quality",
  type: "run_failed",
  severity: "critical",
  status: "open",
  lifecycle_state: "detected",
  triggering_pipeline_run_id: null,
  summary: "s",
  evidence: {},
  detected_at: "2026-12-20T08:00:00Z",
  resolved_at: null,
  acknowledged_by_id: null,
  acknowledged_at: null,
  condition_cleared_at: null,
  allowed_actions: [],
  ...over,
});

function route(handler: (url: string) => Response) {
  const f = mockFetch();
  f.mockImplementation(async (input) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
    if (url.endsWith("/auth/me")) return jsonResponse({ ...ME, role: "viewer" });
    return handler(url);
  });
  return f;
}

const renderPage = () =>
  render(
    <AuthProvider>
      <IncidentsPage />
    </AuthProvider>,
  );

describe("incident list", () => {
  it("renders rows with severity, type link, pipeline and state; defaults to open only", async () => {
    const f = route(() =>
      jsonResponse({
        items: [inc("i1"), inc("i2", { type: "run_stuck", severity: "warning", status: "acknowledged" })],
        next_cursor: null,
      }),
    );
    renderPage();
    expect(await screen.findByRole("link", { name: "Pipeline failure" })).toHaveAttribute(
      "href",
      "/incidents/i1",
    );
    expect(screen.getByText(/\(acknowledged\)/)).toBeInTheDocument();
    expect(screen.getAllByText("air_quality")).toHaveLength(2);
    const listCall = f.mock.calls.map((c) => String(c[0])).find((u) => u.includes("/incidents"))!;
    expect(listCall).toContain("open_only=true");
    expect(screen.getByRole("link", { name: "Incidents" })).toBeInTheDocument();
  });

  it("switching to All drops open_only and 'Load more' follows the cursor", async () => {
    const f = route((url) =>
      url.includes("cursor=c1")
        ? jsonResponse({ items: [inc("i3", { type: "schema_drift" })], next_cursor: null })
        : jsonResponse({ items: [inc("i1")], next_cursor: "c1" }),
    );
    renderPage();
    await screen.findByRole("link", { name: "Pipeline failure" });
    await userEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => {
      const urls = f.mock.calls.map((c) => String(c[0]));
      expect(urls.some((u) => u.includes("/incidents") && !u.includes("open_only"))).toBe(true);
    });
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByRole("link", { name: "Schema drift" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("shows an empty state", async () => {
    route(() => jsonResponse({ items: [], next_cursor: null }));
    renderPage();
    expect(await screen.findByText("No incidents.")).toBeInTheDocument();
  });

  it("an unavailable (cold) service keeps loading instead of showing an error", async () => {
    route(() => new Response("cold", { status: 503 }));
    renderPage();
    await waitFor(() => expect(screen.getByRole("status")).toBeInTheDocument());
    expect(screen.queryByText("Could not load incidents.")).toBeNull();
  });
});
