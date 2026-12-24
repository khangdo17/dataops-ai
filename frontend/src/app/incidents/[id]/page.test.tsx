import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "@/lib/api";
import { AuthProvider } from "@/lib/auth";
import { ME, errorResponse, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";
import IncidentDetailPage from "./page";

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ replace: vi.fn() }),
  useParams: () => ({ id: "i1" }),
}));
beforeEach(() => {
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => vi.unstubAllGlobals());

const INC = (over: object = {}) => ({
  id: "i1",
  pipeline_id: "p1",
  pipeline_slug: "air_quality",
  type: "run_stuck",
  severity: "critical",
  status: "open",
  lifecycle_state: "detected",
  triggering_pipeline_run_id: null,
  summary: "Run stuck for 2h",
  evidence: { threshold_seconds: 900, note: "<b>raw</b>" },
  detected_at: "2026-12-20T08:00:00Z",
  resolved_at: null,
  acknowledged_by_id: null,
  acknowledged_at: null,
  condition_cleared_at: null,
  allowed_actions: ["comment", "acknowledge", "resolve", "close_no_action"],
  ...over,
});
const TIMELINE = {
  items: [
    {
      id: "e1",
      actor: "system",
      event_type: "detected",
      from_state: null,
      to_state: "detected",
      detail: null,
      occurred_at: "2026-12-20T08:00:00Z",
    },
  ],
  next_cursor: null,
};

function setup(role: string, incident: object, post?: (url: string, body: unknown) => Response) {
  const f = mockFetch();
  f.mockImplementation(async (input, init) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
    if (url.endsWith("/auth/me")) return jsonResponse({ ...ME, role });
    if (init?.method === "POST") return post!(url, JSON.parse(String(init.body)));
    if (url.endsWith("/timeline?limit=100")) return jsonResponse(TIMELINE);
    if (url.includes("/intelligence/status")) return errorResponse(404, "NOT_FOUND");
    if (url.includes("/investigations")) return jsonResponse({ items: [], next_cursor: null });
    return jsonResponse(incident);
  });
  render(
    <AuthProvider>
      <IncidentDetailPage />
    </AuthProvider>,
  );
  return f;
}

describe("incident detail", () => {
  it("shows summary, evidence as text and the timeline; operator sees action buttons", async () => {
    setup("operator", INC());
    expect(await screen.findByText("Run stuck for 2h")).toBeInTheDocument();
    expect(screen.getByText("<b>raw</b>")).toBeInTheDocument(); // not interpreted as HTML
    expect(await screen.findByText("Detected", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Acknowledge" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resolve" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reopen" })).toBeNull();
  });

  it("viewer is read-only: no write controls at all", async () => {
    setup("viewer", INC({ allowed_actions: [] }));
    await screen.findByText("Run stuck for 2h");
    // the frame has navigation and account buttons; the page itself must offer no write control
    const page = within(screen.getByRole("main"));
    expect(page.queryByRole("button")).toBeNull();
    expect(page.queryByRole("textbox")).toBeNull();
  });

  it("buttons follow allowed_actions (terminal incident offers reopen, not resolve)", async () => {
    setup("operator", INC({ lifecycle_state: "resolved", status: "resolved", allowed_actions: ["comment", "reopen"] }));
    expect(await screen.findByRole("button", { name: "Reopen" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull();
  });

  it("acknowledge posts and re-renders from the response", async () => {
    const f = setup("operator", INC(), () =>
      jsonResponse(
        INC({ status: "acknowledged", allowed_actions: ["comment", "unacknowledge", "resolve", "close_no_action"] }),
      ),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Acknowledge" }));
    expect(await screen.findByRole("button", { name: "Unacknowledge" })).toBeInTheDocument();
    const post = f.mock.calls.find(
      (c) => (c[1] as RequestInit)?.method === "POST" && String(c[0]).includes("/incidents/"),
    )!;
    expect(String(post[0])).toMatch(/\/incidents\/i1\/acknowledge$/);
  });

  it("resolve sends the chosen method and reason", async () => {
    const f = setup("operator", INC(), () => jsonResponse(INC({ lifecycle_state: "resolved", status: "resolved", allowed_actions: ["comment", "reopen"] })));
    await screen.findByText("Run stuck for 2h");
    await userEvent.type(screen.getByLabelText(/Reason/), "checked upstream");
    await userEvent.click(screen.getByRole("button", { name: "Resolve" }));
    await screen.findByRole("button", { name: "Reopen" });
    const post = f.mock.calls.find(
      (c) => (c[1] as RequestInit)?.method === "POST" && String(c[0]).includes("/incidents/"),
    )!;
    expect(JSON.parse(String((post[1] as RequestInit).body))).toEqual({
      resolution_method: "manual_override",
      resolution_reason: "checked upstream",
    });
  });

  it("condition-cleared notice suggests resolving and defaults to the system method", async () => {
    setup("operator", INC({ condition_cleared_at: "2026-12-20T09:00:00Z" }));
    expect(await screen.findByRole("note")).toHaveTextContent(/consider resolving/);
    expect(screen.getByLabelText("Resolution method")).toHaveValue("system_detected_recovery");
  });

  it("409 shows the server message and refreshes the incident", async () => {
    let gets = 0;
    const f = mockFetch();
    f.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
      if (url.endsWith("/auth/me")) return jsonResponse({ ...ME, role: "operator" });
      if (init?.method === "POST")
        return errorResponse(409, "ALREADY_ACKNOWLEDGED", "The incident is already acknowledged.");
      if (url.includes("/timeline")) return jsonResponse(TIMELINE);
      gets += 1;
      return jsonResponse(
        gets === 1 ? INC() : INC({ status: "acknowledged", allowed_actions: ["comment", "unacknowledge", "resolve"] }),
      );
    });
    render(
      <AuthProvider>
        <IncidentDetailPage />
      </AuthProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Acknowledge" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The incident is already acknowledged.");
    await waitFor(() => expect(screen.getByRole("button", { name: "Unacknowledge" })).toBeInTheDocument());
  });

  it("404 shows not found", async () => {
    const f = mockFetch();
    f.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
      if (url.endsWith("/auth/me")) return jsonResponse(ME);
      return errorResponse(404, "INCIDENT_NOT_FOUND", "Incident not found.");
    });
    render(
      <AuthProvider>
        <IncidentDetailPage />
      </AuthProvider>,
    );
    expect(await screen.findByText("Incident not found.")).toBeInTheDocument();
  });

  it("cold start (503) keeps loading, no error", async () => {
    const f = mockFetch();
    f.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
      if (url.endsWith("/auth/me")) return jsonResponse(ME);
      return new Response("cold", { status: 503 });
    });
    render(
      <AuthProvider>
        <IncidentDetailPage />
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByRole("status")).toBeInTheDocument());
    expect(screen.queryByText("Could not load the incident.")).toBeNull();
  });

  it("after validating, Resolve sends automated_revalidation (no stale form)", async () => {
    let state = "recovery_executing";
    const bodies: unknown[] = [];
    const f = mockFetch();
    f.mockImplementation(async (input, init) => {
      const url = String(input);
      const post = init?.method === "POST";
      if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
      if (url.endsWith("/auth/me")) return jsonResponse({ ...ME, role: "operator" });
      if (url.endsWith("/validate")) {
        state = "recovery_validated";
        return jsonResponse({});
      }
      if (post) bodies.push(JSON.parse(String(init.body)));
      if (url.endsWith("/timeline?limit=100")) return jsonResponse(TIMELINE);
      if (url.includes("/intelligence/status")) return errorResponse(404, "NOT_FOUND");
      if (url.includes("/investigations")) return jsonResponse({ items: [], next_cursor: null });
      if (url.endsWith("/recovery-recommendations"))
        return jsonResponse({ can_propose: false, items: [] });
      if (url.endsWith("/audit")) return jsonResponse([]);
      if (url.endsWith("/recovery-actions"))
        return jsonResponse([
          {
            id: "a1",
            action_type: "advisory_retry",
            status: state === "recovery_executing" ? "executing" : "validated",
            is_simulated: true,
            affected_source_keys: [],
          },
        ]);
      return jsonResponse(INC({ lifecycle_state: state, allowed_actions: ["resolve"] }));
    });
    render(
      <AuthProvider>
        <IncidentDetailPage />
      </AuthProvider>,
    );
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Validate" }));
    await screen.findByRole("option", { name: "Validated recovery" });
    expect(screen.getAllByRole("button", { name: "Resolve" })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Resolve" }));
    await waitFor(() =>
      expect(bodies).toContainEqual({ resolution_method: "automated_revalidation" }),
    );
  });
});
