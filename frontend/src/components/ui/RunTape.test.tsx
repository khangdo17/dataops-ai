import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SCENARIOS } from "@/demo/data";
import { RunTape } from "./RunTape";

const tape = (key: string) => {
  const s = SCENARIOS.find((x) => x.key === key)!;
  const runs = s.runs.flatMap((r) => (r.started_at ? [{ ...r, started_at: r.started_at }] : []));
  return render(
    <RunTape
      runs={runs}
      until={s.incident.detected_at}
      freshness={{
        thresholdSeconds: s.freshness.freshness_threshold_seconds,
        evaluated: s.freshness.is_breached !== null,
      }}
    />,
  ).container;
};

describe("run timeline freshness shading", () => {
  it("stays neutral while the last success is younger than the limit", () => {
    const el = tape("partial_failure_streak"); // healthy: 59 min of a 90 min limit
    expect(el.querySelector(".tape-wait")).not.toBeNull();
    expect(el.querySelector(".tape-breach")).toBeNull();
    expect(screen.getByText(/within the 90 min freshness limit/)).toBeInTheDocument();
  });

  it("turns red only from the moment the limit is passed", () => {
    const el = tape("freshness_sla_breach");
    expect(el.querySelector(".tape-breach")).not.toBeNull();
    // last success ended 23:19:27, limit 6 h
    expect(screen.getByText(/6 h freshness limit was passed at 2026-12-20 05:19Z/)).toBeInTheDocument();
  });

  it("claims nothing when the pipeline could not be observed", () => {
    const el = tape("connector_unavailable");
    expect(el.querySelector(".tape-breach")).toBeNull();
    expect(screen.getByText(/Freshness is not evaluated/)).toBeInTheDocument();
  });
});
