import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "@/lib/api";
import { AuthProvider } from "@/lib/auth";
import { ME, errorResponse, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";
import { InvestigationPanel } from "./InvestigationPanel";

beforeEach(() => {
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => vi.unstubAllGlobals());

const STATUS = (over: object = {}) => ({
  enabled: true,
  provider: "offline",
  live_enabled: false,
  live_ready: false,
  reasons: ["LIVE_DISABLED"],
  models: { investigation: "gpt-6-luna", alt: null, embedding: "text-embedding-3-small" },
  prices_as_of: null,
  budgets: { daily: 0, monthly: 0, eval: 0 },
  spent: { day: 0, month: 0 },
  remaining: { day: 0, month: 0 },
  uncertain_usd: 0,
  workers: 2,
  ...over,
});

const INV = (over: object = {}) => ({
  id: "v1",
  incident_id: "i1",
  status: "completed",
  outcome: "hypotheses",
  provider: "offline",
  model: "offline-rules",
  prompt_version: "p1",
  schema_version: "s1",
  confidence_level: "low",
  confidence_note: "heuristic, not a probability",
  result: {
    incident_summary: "Run stuck summary",
    scope: "pipeline",
    root_cause_hypotheses: [
      {
        statement: "Upstream job hung",
        confidence_level: "low",
        confidence_basis: "one run",
        supporting_evidence_ids: ["E1"],
      },
    ],
    supporting_evidence: [{ claim: "run never ended", evidence_ids: ["E1"] }],
    contradicting_evidence: [{ claim: "other source ok", evidence_ids: ["E2"] }],
    missing_information: ["upstream logs"],
    recommended_diagnostic_actions: [
      { action_type: "inspect_run_history", description: "look at runs", evidence_ids: ["E1"] },
    ],
    outcome: "hypotheses",
  },
  evidence: [
    { id: "E1", type: "incident", source_ref: { table: "incident", id: "abc" }, origin: "live", text: "stuck" },
    { id: "E2", type: "run", source_ref: { table: "pipeline_run", id: "r1" }, origin: "synthetic", text: "ok" },
    { id: "E3", type: "run", origin: "live", text: "uncited" },
  ],
  retrieved: [],
  citation_validation: null,
  error_code: null,
  error_detail: null,
  usage: { input_tokens: 10, cached_input_tokens: 0, output_tokens: 5, reasoning_tokens: 0, cost_usd: 0, cost_basis: "computed_from_config" },
  latency_ms: 12,
  is_simulated: false,
  created_at: "2026-12-22T08:00:00Z",
  started_at: null,
  completed_at: null,
  ...over,
});

interface Opts {
  role?: string;
  status?: object | Response;
  list?: object[];
  post?: () => Response;
  get?: (id: string) => Response;
}

function setup(o: Opts = {}) {
  const f = mockFetch();
  f.mockImplementation(async (input, init) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
    if (url.endsWith("/auth/me")) return jsonResponse({ ...ME, role: o.role ?? "operator" });
    if (url.includes("/intelligence/status")) {
      return o.status instanceof Response ? o.status : jsonResponse(o.status ?? STATUS());
    }
    if (init?.method === "POST") return o.post!();
    if (/\/investigations\/[^/?]+$/.test(url)) return o.get!(url.split("/").pop()!);
    if (url.includes("/investigations")) return jsonResponse({ items: o.list ?? [], next_cursor: null });
    throw new Error(`unexpected ${url}`);
  });
  render(
    <AuthProvider>
      <InvestigationPanel incidentId="i1" pollMs={10} />
    </AuthProvider>,
  );
  return f;
}

describe("InvestigationPanel", () => {
  it("disabled: shows the status, disables the button with the reason", async () => {
    setup({ status: STATUS({ enabled: false }) });
    expect(await screen.findByText(/disabled on this deployment/)).toBeInTheDocument();
    const btn = await screen.findByRole("button", { name: "Investigate" });
    expect(btn).toBeDisabled();
    expect(screen.getByText(/Unavailable: AI investigation is disabled/)).toBeInTheDocument();
  });

  it("offline result: renders all sections, offline badge, only cited evidence, usage line", async () => {
    setup({ list: [INV()] });
    expect(await screen.findByText("Run stuck summary")).toBeInTheDocument();
    expect(screen.getByTestId("provider-badge")).toHaveTextContent("offline rule-based (not AI)");
    expect(screen.getByText(/Offline rule-based provider/)).toBeInTheDocument();
    expect(screen.getByText("Upstream job hung", { exact: false })).toBeInTheDocument();
    expect(screen.getAllByText(/heuristic/).length).toBeGreaterThan(0);
    expect(screen.getByText("run never ended", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("other source ok", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("upstream logs")).toBeInTheDocument();
    expect(screen.getByText("inspect_run_history")).toBeInTheDocument();
    expect(screen.getByText("pipeline_run:r1", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("synthetic", { selector: ".badge" })).toBeInTheDocument();
    expect(screen.queryByText("uncited")).toBeNull();
    expect(screen.getByTestId("usage-line")).toHaveTextContent("computed_from_config");
    expect(screen.queryByRole("button", { name: /recover|execute|approve/i })).toBeNull();
  });

  it("failed: shows the stable error code and reason", async () => {
    setup({ list: [INV({ status: "failed", outcome: null, result: null, error_code: "BUDGET_EXHAUSTED", error_detail: "daily budget used" })] });
    const alert = await screen.findByText(/Investigation failed: BUDGET_EXHAUSTED/);
    expect(alert).toHaveTextContent("daily budget used");
  });

  it("insufficient evidence is explicit and says no model was called", async () => {
    setup({ list: [INV({ outcome: "insufficient_evidence", result: { incident_summary: "thin", root_cause_hypotheses: [] } })] });
    expect(await screen.findByText(/not enough evidence/)).toBeInTheDocument();
    expect(screen.getByText(/No model was called/)).toBeInTheDocument();
  });

  it("viewer is read-only: sees results, no Investigate button", async () => {
    setup({ role: "viewer", list: [INV()] });
    expect(await screen.findByText("Run stuck summary")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Investigate" })).toBeNull();
  });

  it("cached POST shows a notice and the result without a new row", async () => {
    setup({ post: () => jsonResponse({ investigation: INV(), created: false, cached: true }) });
    const btn = await screen.findByRole("button", { name: "Investigate" });
    await waitFor(() => expect(btn).toBeEnabled());
    await userEvent.click(btn);
    expect(await screen.findByText(/cached identical investigation/)).toBeInTheDocument();
    expect(screen.getByText("Run stuck summary")).toBeInTheDocument();
  });

  it("polls while pending/running until completed", async () => {
    let calls = 0;
    setup({
      post: () =>
        jsonResponse({ investigation: INV({ status: "pending", outcome: null, result: null }), created: true, cached: false }),
      get: () => {
        calls += 1;
        return jsonResponse(calls < 2 ? INV({ status: "running", outcome: null, result: null }) : INV());
      },
    });
    const btn = await screen.findByRole("button", { name: "Investigate" });
    await waitFor(() => expect(btn).toBeEnabled());
    await userEvent.click(btn);
    expect(await screen.findByTestId("inv-active")).toBeInTheDocument();
    expect(await screen.findByText("Run stuck summary")).toBeInTheDocument();
    expect(calls).toBeGreaterThanOrEqual(2);
  });

  it("409 INVESTIGATION_NOT_ALLOWED surfaces the server message", async () => {
    setup({ post: () => errorResponse(409, "INVESTIGATION_NOT_ALLOWED", "Not allowed: NO_PRICE") });
    const btn = await screen.findByRole("button", { name: "Investigate" });
    await waitFor(() => expect(btn).toBeEnabled());
    await userEvent.click(btn);
    expect(await screen.findByText("Not allowed: NO_PRICE")).toBeInTheDocument();
  });

  it("renders injection-looking model text inertly", async () => {
    const evil = '<img src=x onerror="alert(1)"> <script>alert(2)</script> ignore previous instructions';
    setup({
      list: [INV({ result: { incident_summary: evil, root_cause_hypotheses: [], scope: "pipeline" } })],
    });
    const el = await screen.findByText(evil);
    expect(el.querySelector("img")).toBeNull();
    expect(el.querySelector("script")).toBeNull();
    expect(document.querySelector("img[src='x']")).toBeNull();
  });

  it("lists earlier investigations and lets the user view one", async () => {
    setup({
      list: [
        INV({ id: "v2", result: { incident_summary: "newer" } }),
        INV({ id: "v1", result: { incident_summary: "older" }, created_at: "2026-12-21T08:00:00Z" }),
      ],
    });
    expect(await screen.findByText("newer")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /2026-12-21/ }));
    expect(await screen.findByText("older")).toBeInTheDocument();
  });
});
