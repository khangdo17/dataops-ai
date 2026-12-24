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

  it("keeps focus on the next action and ends it on the outcome", async () => {
    const user = userEvent.setup();
    render(<Walkthrough scenario={SCENARIOS[0]!} />);
    screen.getByRole("button", { name: "Run detection" }).focus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: "Investigate" })).toHaveFocus();
    for (let i = 0; i < 6; i++) await user.keyboard("{Enter}");
    expect(screen.getByRole("region", { name: "Outcome" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Restart" }));
    expect(screen.getByRole("button", { name: "Run detection" })).toHaveFocus();
  });

  it("shows both pipelines' recorded runs as tapes and leads into the walkthrough", () => {
    const { container } = render(<DemoPage />);
    expect(container.querySelectorAll(".tape")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Start the guided walkthrough" })).toHaveAttribute(
      "href",
      "/demo/scenarios/pipeline_failure",
    );
  });

  it("labels the dashboard data as simulated", () => {
    render(<DemoPage />);
    expect(screen.getAllByText("Simulated").length).toBeGreaterThanOrEqual(2);
  });
});
