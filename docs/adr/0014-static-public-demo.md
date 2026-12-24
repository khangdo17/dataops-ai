# ADR 0014 — Static recorded public demo

**Status:** Accepted (owner's MVP brief, 2026-12-24). Amends ADR 0004 for the first release.

## Context
ADR 0004 specified an unauthenticated `public_demo` router with visitor-driven simulation writes.
ADR 0006 asks that the first impression not depend on a sleeping backend. The owner asked for the
simpler and safer option.

## Decision
`/demo` is static. `tools/demo/export_demo.py` drives the real application (detection,
investigation with the offline provider, recovery) in a throwaway schema and writes
`frontend/src/demo/data.json`, which is bundled into the frontend. No `public_demo` router exists.
The browser keeps only the current step; nothing is sent or stored.

The exporter sets `retrieval_corroborate_below=0.0`: the frozen value (0.35) was calibrated for real
embeddings and suppresses nearly all offline-embedder matches. It affects the recording only.

## Alternatives
The ADR 0004 router: needs rate limits, cleanup and abuse handling, and wakes Render and Neon on
every visit.

## Consequences
No anonymous writes, cost or cross-visitor state. Visitors cannot create their own failures. The
recording goes stale when behaviour changes and must be re-exported. A future interactive demo must
follow ADR 0004's isolation rules.
