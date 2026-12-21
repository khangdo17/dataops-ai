import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { HealthBadge } from "./HealthBadge";

describe("HealthBadge three-way rendering", () => {
  it("renders healthy / failed / unknown as three distinct states", () => {
    const { container } = render(
      <>
        <HealthBadge health="healthy" />
        <HealthBadge health="failed" />
        <HealthBadge health="unknown" />
      </>,
    );
    const badges = [...container.querySelectorAll(".badge")];
    expect(badges.map((b) => b.className)).toEqual([
      "badge badge-healthy",
      "badge badge-failed",
      "badge badge-unknown",
    ]);
    expect(screen.getByText(/Healthy/)).toBeInTheDocument();
    expect(screen.getByText(/Failed/)).toBeInTheDocument();
  });

  it("unknown is 'Collection degraded' and never carries the failed styling or text", () => {
    const { container } = render(<HealthBadge health="unknown" />);
    expect(container).toHaveTextContent("Collection degraded");
    expect(container).not.toHaveTextContent("Failed");
    expect(container.querySelector(".badge-failed")).toBeNull();
    expect(container.querySelector("[data-health='unknown']")).not.toBeNull();
  });
});
