import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "@/lib/api";
import { AuthProvider } from "@/lib/auth";
import { ME, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";
import PipelinesPage from "./page";

vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => ({ replace: vi.fn() }) }));
beforeEach(() => {
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => vi.unstubAllGlobals());

const item = (slug: string, health: string, breached: boolean | null) => ({
  pipeline_id: slug,
  slug,
  display_name: slug.toUpperCase(),
  latest_run_status: "succeeded",
  observed_health: health,
  is_breached: breached,
  last_synced_at: "2026-12-20T08:00:00Z",
  open_incident_count: 2,
});

describe("pipelines page", () => {
  it("renders three distinct health states with links to detail pages", async () => {
    const f = mockFetch();
    f.mockResolvedValueOnce(jsonResponse(tokenBody()));
    f.mockResolvedValueOnce(jsonResponse(ME));
    f.mockResolvedValueOnce(
      jsonResponse({ items: [item("a", "healthy", false), item("b", "failed", true), item("c", "unknown", null)] }),
    );
    const { container } = render(
      <AuthProvider>
        <PipelinesPage />
      </AuthProvider>,
    );
    expect(await screen.findByText("Collection degraded")).toBeInTheDocument();
    expect(container.querySelectorAll(".badge-healthy")).toHaveLength(1);
    expect(container.querySelectorAll(".badge-failed")).toHaveLength(1);
    expect(container.querySelectorAll(".badge-unknown")).toHaveLength(1);
    expect(screen.getByRole("link", { name: "A" })).toHaveAttribute("href", "/pipelines/a");
    // freshness breach note only for the failed one, never for unknown
    expect(screen.getAllByText(/freshness breached/)).toHaveLength(1);
    expect(screen.getAllByRole("link", { name: "2" })[0]).toHaveAttribute("href", "/incidents?pipeline_id=a");
    expect(String(f.mock.calls[2]![0])).toMatch(/\/metrics\/overview$/);
  });
});
