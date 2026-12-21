import type { ObservedHealth } from "@/lib/api";

/**
 * Three-way health (docs/API_SPEC.md 4.3, 7). `unknown` is a distinct grey
 * "collection degraded" state, never the red of `failed`. Colour is never the only
 * signal: each state has its own glyph and text.
 */
const CONFIG: Record<ObservedHealth, { glyph: string; label: string }> = {
  healthy: { glyph: "●", label: "Healthy" },
  failed: { glyph: "✕", label: "Failed" },
  unknown: { glyph: "?", label: "Collection degraded" },
};

export function HealthBadge({ health }: { health: ObservedHealth }) {
  const c = CONFIG[health] ?? CONFIG.unknown;
  return (
    <span className={`badge badge-${health in CONFIG ? health : "unknown"}`} data-health={health}>
      <span aria-hidden="true">{c.glyph}</span> {c.label}
    </span>
  );
}
