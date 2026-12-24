import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "@/lib/api";
import { AuthProvider } from "@/lib/auth";
import { ME, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";
import OverviewPage from "./page";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn() }),
  usePathname: () => "/overview",
}));
beforeEach(() => {
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => vi.unstubAllGlobals());

const item = (slug: string, health: string) => ({
  pipeline_id: slug,
  slug,
  display_name: slug.toUpperCase(),
  latest_run_status: "succeeded",
  observed_health: health,
  is_breached: false,
  last_synced_at: "2026-12-20T08:00:00Z",
  open_incident_count: 0,
});

describe("overview page", () => {
  it("states what needs attention and lists problem pipelines first", async () => {
    const f = mockFetch();
    f.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
      if (url.endsWith("/auth/me")) return jsonResponse(ME);
      if (url.endsWith("/metrics/overview"))
        return jsonResponse({ items: [item("a", "healthy"), item("b", "failed")] });
      return jsonResponse({ items: [], next_cursor: null });
    });
    render(
      <AuthProvider>
        <OverviewPage />
      </AuthProvider>,
    );
    expect(await screen.findByText("Needs attention: 1 pipeline failed.")).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(["B", "A"]);
    expect(await screen.findByText("No open incidents.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Overview" })).toHaveAttribute("aria-current", "page");
  });
});
