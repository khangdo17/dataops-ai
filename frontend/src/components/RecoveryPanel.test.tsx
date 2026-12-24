import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setAccessToken, setUnauthenticatedHandler } from "@/lib/api";
import { AuthProvider } from "@/lib/auth";
import { ME, jsonResponse, mockFetch, tokenBody } from "@/test/helpers";
import { RecoveryPanel } from "./RecoveryPanel";

vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => ({ replace: vi.fn() }) }));
beforeEach(() => {
  setAccessToken(null);
  setUnauthenticatedHandler(null);
});
afterEach(() => vi.unstubAllGlobals());

const ACTION = (status: string) => ({
  id: "a1",
  incident_id: "i1",
  pipeline_slug: "sim_x",
  is_simulated: true,
  action_type: "advisory_retry",
  executor: "mock_action",
  status,
  affected_source_keys: ["google_aq"],
  rationale: "r",
  deep_link: null,
  copyable_command: null,
  proposed_at: "2026-12-20T08:00:00Z",
  validation_result: null,
});

function setup(user: object, status: string) {
  const posts: string[] = [];
  mockFetch().mockImplementation(async (input, init) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody());
    if (url.endsWith("/auth/me")) return jsonResponse(user);
    if (init?.method === "POST") {
      posts.push(url);
      return jsonResponse(ACTION("approved"));
    }
    if (url.endsWith("/recovery-recommendations"))
      return jsonResponse({ incident_id: "i1", can_propose: false, affected_source_keys: [], items: [] });
    if (url.endsWith("/audit")) return jsonResponse([]);
    return jsonResponse([ACTION(status)]);
  });
  render(
    <AuthProvider>
      <RecoveryPanel incidentId="i1" simulated onChanged={() => {}} />
    </AuthProvider>,
  );
  return posts;
}

describe("RecoveryPanel", () => {
  it("offers approval for a proposal and never execution", async () => {
    const posts = setup(ME, "proposed");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(posts[0]).toMatch(/\/recovery-actions\/a1\/approve$/));
    expect(screen.queryByRole("button", { name: "Run simulated recovery" })).toBeNull();
  });

  it("hides execution from an operator without the recovery scope", async () => {
    setup({ ...ME, role: "operator", recovery_execute_scope: false }, "approved");
    expect(await screen.findByText(/recovery:execute scope/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run simulated recovery" })).toBeNull();
  });
});
