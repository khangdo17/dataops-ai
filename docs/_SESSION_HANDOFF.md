# Session Handoff Record (internal — not a Phase 0/0.1/1 deliverable)

Persisted at the project owner's request before context compaction risk, so continuation (in this session or a fresh one) doesn't depend on conversation history. Analogous in spirit to `docs/_team_tasklist.md` (which remains the detailed task-by-task ledger) — this file is the compressed "what happened and why" layer above it.

## Where things stand

Phases 0, 0.1, 1, 1.1 and 2 are **merged to `main`** (PR #1 `548fb7f`, PR #2 `d0ce33f`; CI green on both; the repo is public). **Phase 3 (Data Quality & Incident Management) is open as PR #3, not merged**: commits `98680d5` (feature) and `0082df6` (test-fixture fix). GitHub CI ran on the PR head and all six jobs passed (backend, frontend, import boundaries and drift, compose smoke, secret scan, collection rehearsal). Nothing is deployed, no cloud resource exists, no DNS changed, no upstream credential or OpenAI key was requested or used, and the scheduled workflow still has its schedule commented out. No teammates are active.

Read first for Phase 3: `docs/PHASE3_CONTRACT.md` and ADR 0011 (five distinct concepts: condition cleared / resolved / closed / reopened / new episode; observation gate; narrow `run_stuck` auto-resolve enforced by a DB CHECK; reopen split between episode types and run-triggered types; severity high→critical, medium→warning).

Final verification of the committed tree (fresh clone of `0082df6`): backend 427, `tests/ci` 35, frontend 70, drift 0, import boundaries 0, lint/format/lint-imports/typecheck/build clean, gitleaks (full history), pip-audit and npm audit clean. One real defect was found and fixed during that check: an unclosed probe connection in the control-plane test fixture could hang the suite in a fresh checkout.

Known limitations and unresolved risks: column-signature drift not implemented; `POST /incidents` deferred; thresholds untuned on real history; TRUNCATE bypasses the append-only trigger until a restricted DB role exists; pooled/Neon behavior of the detector unverified (same lock-engine guard as ADR 0010); run-based rules only look at the last 24 h so the static demo fixtures only produce freshness incidents; tests assume a local Postgres and share one database across processes.

Next (needs owner approval): merge PR #3; then Phase 4 (AI investigation and RAG). A detailed Phase 4 plan is drafted in the owner's plan file (`/Users/macos/.claude/plans/6e87ce9b-c7a9-4eac-aa8d-d91510cba3dc-drafts/plan-for-review.md`) and lists the owner decisions it needs (trigger policy, budgets, synthetic corpus B history, key handling, model choice). Do not start Phase 4, request an API key, or spend OpenAI credits without approval.

## Key architectural decisions (durable — don't re-litigate without a new ADR)

- **Added in Phase 1/1.1:** ADR 0005 (foundation/auth), 0006 (zero-cost deployment, same-site cookie design), 0007 (scheduler modes `local|external`, advisory-lock concurrency), 0008 (OpenAI provider, budgets, caching, degradation; public demo zero LLM).

- Modular monolith: FastAPI + Next.js + one PostgreSQL+pgvector instance. One-directional import dependency Intelligence → Control → Data, CI-enforced.
- Canonical DB model lives in `docs/DATA_MODEL.md` alone — no other doc redefines an entity.
- Incident dedup is a non-null `dedup_key` (run-triggered types key on the run id; episode-based types key on a deterministic uuid5 of an episode-boundary fact), not the old broken `(pipeline_id, type, triggering_pipeline_run_id)` nullable tuple.
- No exactly-once claim anywhere without naming the specific DB constraint that makes it true; sync/polling/scheduling/AI-triggering are at-least-once, made safe by idempotent upserts.
- Simulation isolation is DB-structural (composite-FK pinned to `is_simulated`, `CHECK`-constrained credential table), not an app-layer convention.
- Public demo (`docs/adr/0004-public-demo-isolation.md`, Final/Accepted) reuses that same isolation verbatim via a separate unauthenticated router with zero import of real collectors/recovery-execute/live-investigation-trigger; sample investigations are pre-generated, never a live per-view LLM call.
- Recovery stays advisory-only; validation is per-source (`target.affected_source_keys`), never aggregate-run-status; resolve is always human-clicked (3 `resolution_method` values, none zero-click).
- Connector health is a 3-way state (healthy/failed/unknown) — a DataOps-side fault must never read as a pipeline failure.
- Single in-process scheduler singleton; MVP is a hard single-process deployment constraint; no horizontal replicas without a separately-designed distributed lock.
- **New, this pre-Phase-1 step**: once Phase 1 code exists, Alembic migrations are the executable source of truth for DB schema structure and FastAPI/Pydantic models (+ generated OpenAPI) are the executable source of truth for the API contract — `DATA_MODEL.md`/`API_SPEC.md` become rationale documents kept in sync with code, not the reverse (`SYSTEM_DESIGN.md` §16). A Phase 1 CI drift-check job is specified (not built) to enforce this.

## Resolved findings from Phase 0.1's final consistency pass (fixed, not just noted)

- 3 stale `(pipeline_id, type, triggering_pipeline_run_id)` references in `AI_AGENT_DESIGN.md` and `TEST_STRATEGY.md` (×2) — fixed to `dedup_key`. (`DATA_MODEL.md`'s own historical mentions of the old tuple, in its "what changed"/"the Phase 0 bug, precisely" sections, are intentional and were left alone.)
- A self-contradictory "exactly-once" claim in `DATA_MODEL.md` §8 (investigation table) — reframed as at-least-once triggering, exactly-once-stored via the unique index.
- 2 real hardening gaps qa-security-reviewer found adversarially in the Item-4 sign-off (missing composite-FK/CHECK pin on `simulation_run`; missing import-exception cross-reference in `SYSTEM_DESIGN.md` §4) — fixed directly by team-lead since original file owners had retired.
- 1 R10 gap: `incident_event.detail`'s `resolution_method` convention listed only 2 of 3 legal values — fixed.
- `docs/_team_tasklist.md` row 37 (ADR 0004 status) was stale after finalization — updated to reflect Final/Accepted.
- **Lesson recorded in `ARCHITECTURE_REVIEW.md`**: several of these gaps existed precisely because they fell outside any individual teammate's file-ownership scope, or because a file's owner had already retired by the time a downstream issue surfaced. A tracking-list "done" is a claim, not independent proof.

## Completed tasks (full detail: `docs/_team_tasklist.md` rows 1-45, all `done`)

Phase 0: all 16 rows. Phase 0.1: all rows 17-45, including the team-lead-owned wrap-up (`docs/ARCHITECTURE_REVIEW.md` compiled with all 9 items RESOLVED; `docs/PRD.md`/`docs/ROADMAP.md`/`CLAUDE.md` updated for revised MVP scope, public-demo isolation, and v0.1-v1.0 incremental release slices).

## Completed (pre-Phase-1 step)

1. ~~Review git diff for consistency~~ — done, clean.
2. ~~Create one dedicated Phase 0.1 commit, no push~~ — done: `0a850ae`, working tree clean, not pushed.
3. ~~Confirm exact Phase 1 scope from `docs/ROADMAP.md`~~ — done, restated verbatim to the owner alongside the plan (no scope expansion).
4. ~~Translate architecture invariants into executable acceptance test specifications~~ — done: new section in `TEST_STRATEGY.md` ("Architecture Invariant Acceptance Tests"), 8 invariants with file/fixture/assertion, explicitly marked not-yet-executable.
5. ~~Propose a detailed Phase 1 implementation plan~~ — done: presented to the owner (2 implementers + lead, file ownership by module, dependency/checkpoint sequencing, complexity estimates); **awaiting approval**.
6. ~~Single source of truth for schemas/migrations/API contracts~~ — done: `SYSTEM_DESIGN.md` §16 (rule + Phase 1 CI drift-detection mechanism, specified not built); cross-referenced from `DATA_MODEL.md`/`API_SPEC.md`.
7. ~~Gracefully shut down all teammates, clean up the agent team~~ — done: `shutdown_request` sent to all 7 (data-engineer, data-architect, backend-engineer, qa-security-engineer, ai-engineer, impl-docs-engineer, qa-security-reviewer). No further work is owed by or assigned to any of them.

## Pending (owner decisions)

- Approval to push the local commits (never requested so far) and to run GitHub Actions for the first time.
- Approval of the Phase 1.1 deployment design (ADR 0006–0008) and of the proposed Phase 2 scope; no cloud provisioning or deploy until then.
- Open items needing the owner: confirm DNS control of `khangdo.dev`; repo public vs. private (Actions minutes, ADR 0006); freshness-SLA threshold (must reflect ≥15-minute, best-effort cadence); Render Docker-on-free-tier confirmation at provisioning time; re-verify Neon limits at provisioning time.

## Acceptance criteria for this pre-Phase-1 step (owner's own wording) — all met

- Clean working tree after one dedicated Phase 0.1 commit (no push). ✅
- Design specs vs. executable sources of truth clearly distinguished, with a drift-detection mechanism specified. ✅
- This handoff record persisted before compaction risk. ✅
- Proceed solo — no teammates spawned, no application code, no dependency installs, no push. ✅
- Present verification results + commit hash + detailed Phase 1 plan, then stop and wait for approval. ✅ (plan presented; approval pending)
- Team gracefully shut down once no longer needed. ✅

## Hard rules still in force (unchanged — see `CLAUDE.md`)

Sibling repos read-only; DataOps AI never a runtime dependency of either pipeline; deterministic detection before any LLM call; recovery advisory-only; no fabricated benchmarks; no exactly-once claims without naming the constraint; simulation isolation structural, not conventional; public demo reuses it verbatim, never its own second mechanism; exactly two read-only external credentials; single-process MVP deployment constraint; no commit/push without explicit per-instance approval (this step's commit is explicitly approved; a push is not).
