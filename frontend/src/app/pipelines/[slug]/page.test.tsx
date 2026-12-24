import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "@/lib/api";
import { AuthProvider } from "@/lib/auth";
import { ME, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";
import PipelineDetailPage from "./page";

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ replace: vi.fn() }),
  useParams: () => ({ slug: "air_quality" }),
}));

beforeEach(() => {
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => vi.unstubAllGlobals());

const PIPE = {
  id: "p1",
  slug: "air_quality",
  display_name: "Air Quality Monitoring Platform",
  declared_schedule: "cron: 7 * * * *",
  declared_schedule_interval_seconds: 3600,
  job_timeout_seconds: 900,
  has_run_id_correlator: true,
  freshness_threshold_seconds: 7200,
  is_simulated: false,
};
const FRESH = (over: object = {}) => ({
  pipeline_id: "p1",
  slug: "air_quality",
  observed_health: "healthy",
  is_breached: false,
  connector_health: {
    status: "ok",
    consecutive_poll_failures: 0,
    last_successful_poll_at: "2026-12-20T08:00:00Z",
    last_poll_error: null,
  },
  last_known_run_at: "2026-12-20T07:07:03Z",
  freshness_threshold_seconds: 7200,
  ...over,
});
const run = (id: string, status = "succeeded") => ({
  id,
  pipeline_id: "p1",
  external_run_key: `k-${id}`,
  started_at: "2026-12-20T07:07:03Z",
  ended_at: "2026-12-20T07:09:41Z",
  duration_ms: 158000,
  raw_status: status,
  normalized_status: status,
  rows_processed: 16,
  rows_failed: 0,
  error_summary: null,
});

function route(handlers: Record<string, () => Response>) {
  const f = mockFetch();
  f.mockImplementation(async (u) => {
    const url = String(u);
    if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
    if (url.endsWith("/auth/me")) return jsonResponse(ME);
    for (const [k, h] of Object.entries(handlers)) if (url.includes(k)) return h();
    return new Response("{}", { status: 404 });
  });
  return f;
}

describe("pipeline detail page", () => {
  it("shows freshness, connector health, runs; load-more follows the cursor; expand shows sources", async () => {
    const f = route({
      "/runs/r1/sources": () =>
        jsonResponse({
          items: [{ source: "open_meteo_cams", status: "partial_success", api_calls: 19, rows_written: 5, error_message: "<b>timeout</b>" }],
          next_cursor: null,
        }),
      "cursor=c2": () => jsonResponse({ items: [run("r3")], next_cursor: null }),
      "/runs": () => jsonResponse({ items: [run("r1"), run("r2", "failed")], next_cursor: "c2" }),
      "/freshness": () => jsonResponse(FRESH()),
      "/pipelines/air_quality": () => jsonResponse(PIPE),
    });
    render(
      <AuthProvider>
        <PipelineDetailPage />
      </AuthProvider>,
    );
    expect(await screen.findByRole("heading", { name: "Air Quality Monitoring Platform" })).toBeInTheDocument();
    expect(await screen.findByText("Healthy")).toBeInTheDocument();
    expect(screen.getByText("2 h")).toBeInTheDocument();
    const table = await screen.findByRole("table");
    expect(within(table).getAllByRole("row")).toHaveLength(3);

    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => expect(within(screen.getByRole("table")).getAllByRole("row")).toHaveLength(4));
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
    expect(f.mock.calls.some((c) => String(c[0]).includes("cursor=c2"))).toBe(true);

    await userEvent.click(screen.getAllByRole("button", { name: /Show/ })[0]!);
    expect(await screen.findByText("open_meteo_cams")).toBeInTheDocument();
    // Untrusted upstream text is rendered as text, not HTML.
    expect(screen.getByText("<b>timeout</b>")).toBeInTheDocument();
  });

  it("unknown health leads with the degraded explanation, not a failure", async () => {
    route({
      "/runs": () => jsonResponse({ items: [], next_cursor: null }),
      "/freshness": () =>
        jsonResponse(
          FRESH({
            observed_health: "unknown",
            is_breached: null,
            connector_health: {
              status: "error",
              consecutive_poll_failures: 5,
              last_successful_poll_at: "2026-12-20T08:00:00Z",
              last_poll_error: "connection timeout",
            },
          }),
        ),
      "/pipelines/air_quality": () => jsonResponse(PIPE),
    });
    render(
      <AuthProvider>
        <PipelineDetailPage />
      </AuthProvider>,
    );
    expect(await screen.findByText("Collection degraded")).toBeInTheDocument();
    expect(screen.getByText(/not a pipeline failure/)).toBeInTheDocument();
    expect(screen.getByText("not evaluated")).toBeInTheDocument();
    expect(screen.getByText("connection timeout")).toBeInTheDocument();
    expect(screen.queryByText("Failed")).not.toBeInTheDocument();
  });

  it("404 shows 'Pipeline not found.'", async () => {
    route({
      "/runs": () => jsonResponse({ items: [], next_cursor: null }),
      "/freshness": () => jsonResponse({ error: { code: "NOT_FOUND", message: "x" } }, { status: 404 }),
      "/pipelines/air_quality": () => jsonResponse({ error: { code: "NOT_FOUND", message: "x" } }, { status: 404 }),
    });
    render(
      <AuthProvider>
        <PipelineDetailPage />
      </AuthProvider>,
    );
    expect(await screen.findByText("Pipeline not found.")).toBeInTheDocument();
  });
});
