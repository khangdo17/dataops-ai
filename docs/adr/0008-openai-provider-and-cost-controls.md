# ADR 0008 — OpenAI as preferred LLM/embedding provider; cost controls

**Status:** Proposed — design constraints only. No AI code, no API key, no calls exist or are requested in Phase 1.1.

## Context
The owner holds $300 of existing OpenAI API credit and prefers OpenAI. `AI_AGENT_DESIGN.md` / ADR 0003 already require a provider-independent client and direct LLM calls (no agent framework); its example model string is a placeholder.

## Decision (for Phase 4 to implement)
- **Provider abstraction stays.** `intelligence_plane/agent` defines a small `LLMClient`/`Embedder` protocol; `OpenAI` is the default implementation, selected by `LLM_PROVIDER=openai`. Nothing outside the implementation module imports the vendor SDK.
- **Configurable models, none hard-coded:** `LLM_MODEL_INVESTIGATION`, `LLM_MODEL_EMBEDDING` (names chosen in Phase 4 from then-current OpenAI documentation; this ADR does not assert specific model names, prices or limits). The embedding dimension is fixed by the `vector(N)` column; changing embedding models means a migration plus re-embedding, so the model is recorded per chunk.
- **Structured outputs:** the investigation result is requested against a JSON Schema derived from the Pydantic result model and validated again server-side; invalid output is a failed attempt, never trusted text. Prompt-injection controls in `SECURITY.md` §4 are unchanged (sanitized evidence only, allowlisted fields).
- **Token and cost tracking:** every call writes a usage record (provider, model, prompt/completion/cached tokens as returned by the API, computed cost from a configurable price table, incident/investigation id, latency, outcome). Cost numbers shown anywhere are labeled computed-from-config, not billed amounts.
- **Spending limits (defense in depth):** (1) app-level monthly and daily USD budgets (`LLM_MONTHLY_BUDGET_USD`, `LLM_DAILY_BUDGET_USD`) checked **before** each call using a worst-case estimate (max input + max output tokens), refusing at the limit; (2) a dedicated OpenAI project/API key with a provider-side budget or limit — whether and how hard OpenAI enforces that limit is **not verified here** and must be checked in the dashboard before relying on it; (3) the credits themselves are the final cap.
- **Rate limiting:** existing per-incident limits (1 concurrent, 5/hour, `API_SPEC.md` §4.6) plus a global per-hour/day ceiling and bounded evidence size.
- **Caching and dedup:** an investigation is keyed by hash(incident `dedup_key`, evidence-snapshot hash, prompt version, model); an identical key returns the stored investigation instead of calling the API (compatible with the `investigation` table's partial unique index; at-least-once triggering, one stored result). Embeddings are cached by content hash.
- **Graceful degradation:** when budget is exhausted, the key is invalid, the provider errors or times out, investigation status becomes `unavailable` with a reason; detection, incidents, the dashboard and recovery workflow are unaffected (deterministic-first rule, `CLAUDE.md`). Operators see the reason and the remaining budget.
- **Secrets:** `OPENAI_API_KEY` exists only as a server-side secret (Render env var / local `.env`; GitHub secret only if a job needs it). Never in the repo, the frontend bundle, logs or error bodies; secret scrubbing in `SECURITY.md` §2.2 applies.
- **Public demo: zero live LLM cost.** It serves pre-generated investigations (ADR 0004). Enforced in CI now: static rule R5 forbids `public_demo` from importing `intelligence_plane` or the `openai`/`anthropic` packages (tested). Private operator investigations may call the API.
- **Data handling:** only sanitized, allowlisted incident evidence leaves the system (`SECURITY.md` §6). OpenAI's retention/training terms for API data must be reviewed (not verified here) as part of `SECURITY.md` §6.4 before Phase 4.

## Alternatives considered
Anthropic or a local model as default (owner preference and existing credits favor OpenAI; the abstraction keeps them possible); agent frameworks (rejected, ADR 0003).

## Consequences
The $300 budget is spent only by operator-triggered work, and exhaustion degrades gracefully. The cost of embeddings/investigations is unmeasured until Phase 4; no per-investigation cost estimate is claimed.
