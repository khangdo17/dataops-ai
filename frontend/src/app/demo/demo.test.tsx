import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Walkthrough } from "@/components/demo/Walkthrough";
import { SCENARIOS } from "@/demo/data";
import { mockFetch } from "@/test/helpers";
import DemoPage from "./page";

afterEach(() => vi.unstubAllGlobals());

describe("public demo", () => {
  it("contains only simulated, offline recorded data for all six scenarios", () => {
    expect(SCENARIOS).toHaveLength(6);
    for (const s of SCENARIOS) {
      expect(s.incident.is_simulated).toBe(true);
      expect(s.action.is_simulated).toBe(true);
      expect(s.action.executor).toBe("mock_action");
      expect(s.investigation.provider).toBe("offline");
      expect(s.incident.pipeline_slug).toMatch(/^sim_/);
    }
  });

  it("walks a failure through to resolution without any network request", async () => {
    const f = mockFetch();
    const user = userEvent.setup();
    render(<Walkthrough scenario={SCENARIOS[0]!} />);
    expect(screen.queryByRole("region", { name: "Incident" })).toBeNull();
    for (const label of [
      "Run detection",
      "Investigate",
      "Show recommendation",
      "Approve advisory_retry",
      "Run simulated recovery",
      "Validate",
      "Resolve incident",
    ]) {
      await user.click(screen.getByRole("button", { name: label }));
    }
    expect(screen.getByRole("region", { name: "Outcome" })).toHaveTextContent("resolved");
    expect(screen.getByRole("region", { name: "Validation" })).toHaveTextContent(
      "original_source_recovered",
    );
    expect(f).not.toHaveBeenCalled();
  });

  it("labels the dashboard data as simulated", () => {
    render(<DemoPage />);
    expect(screen.getAllByText("Simulated").length).toBeGreaterThanOrEqual(2);
  });
});
