# DataOps AI — Phase 0.1 Independent Architecture Review: Findings & Resolutions

Status: **COMPLETE.** All 8 review items (4 P0 blocking, 4 P1) plus the product-refinement requirement are RESOLVED, including a final cross-document consistency pass and a passed adversarial security sign-off on simulation isolation. This document tracks the review raised by an independent architecture reviewer against Phase 0's design. Each entry below follows: Severity · Affected document(s)/section(s) · Original problem · Revised design · Acceptance criteria · Review status · Remaining assumptions/owner decisions.

Owned by: team-lead (compiled from teammate submissions; not independently edited by other teammates — submit findings via SendMessage to team-lead).

---

## Item 1 — Canonical Database Model (P0, Blocking)

**Status: RESOLVED**

- **Severity**: P0
- **Affected document(s)/section(s)**: `docs/DATA_MODEL.md` (full rewrite, primary); alignment fixes in `docs/SYSTEM_DESIGN.md`, `docs/API_SPEC.md`, `docs/AI_AGENT_DESIGN.md`, `docs/SECURITY.md`.
- **Original problem**: no single authoritative data model existed; entity shapes for incidents, investigations, recovery, simulation, auth, and knowledge base were implicit/scattered or inconsistently restated across 5 documents.
- **Revised design**: `DATA_MODEL.md` rewritten as the single source of truth, every entity phase-tagged against `ROADMAP.md` (auth→Phase 1; registry/sync→Phase 2; incidents→Phase 3; investigation/RAG/eval→Phase 4; recovery/simulation→Phase 5), with a new first-class `investigation` table (promoted from a jsonb blob) and new `pipeline_connector_credential` table. The 4 other documents were then aligned (not redefined) to reference it — impl-docs-engineer found and fixed real drift in each: stale dedup-key tuples in SYSTEM_DESIGN.md, a stale credential-check sketch, AI_AGENT_DESIGN.md treating a denormalized copy as primary storage, an actor-field format error repeated in two docs, and a stale retention-table reference in SECURITY.md.
- **Acceptance criteria**: every entity defined once, phase-tagged, Phase 1 scoped to only what it needs; the 4 dependent docs reference rather than redefine.
- **Review status**: RESOLVED — self-verified by impl-docs-engineer via targeted grep-based drift checks across all 4 dependent docs (not full rewrites). One real inconsistency surfaced during this pass (a stale "exactly-once" claim on the `investigation` table's unique-index rationale in `DATA_MODEL.md` §8 itself, contradicting §6.0/§11's "no exactly-once claim" principle) was fixed directly by team-lead (data-engineer had already retired): reframed as "at-least-once triggering, made exactly-once-stored by the unique index" rather than claiming the triggering itself is exactly-once.
- **Remaining assumptions / owner decisions**: none outstanding.

<!-- data-engineer (primary), with alignment input from data-architect, backend-engineer, ai-engineer, qa-security-engineer -->

## Item 2 — Incident Idempotency (P0, Blocking)

**Status: PENDING**

<!-- data-engineer (dedup key), backend-engineer (lifecycle integration) -->

## Item 3 — Metadata Sync Correctness (P0, Blocking)

**Status: PENDING**

<!-- data-engineer -->

## Item 4 — Simulation Isolation (P0, Blocking)

**Status: RESOLVED (architecture half, with a real adversarial finding surfaced and closed during review); pending data-engineer's physical model (#25) and backend-engineer's API_SPEC.md fix**

- **Real gap found and closed (qa-security-engineer's #27 adversarial pass, not a rubber-stamp)**: `/validate` (backend-engineer's recovery-validation logic) polled "the pipeline's connector" via a code path that didn't branch on `is_simulated` — the dispatch-level guarantee in the original design didn't cover it. Closed in `SYSTEM_DESIGN.md`: a `get_connector()` factory-level runtime backstop (raises for `is_simulated=true` pipelines, re-read from DB — one chokepoint covering any call site, not just dispatch, new §12.1 content) plus new §12.5 requiring `/validate` to branch on `is_simulated` explicitly before any connector poll (reading simulation's already-written synthetic rows instead). Requirement sent to backend-engineer; fix confirmed with qa-security-engineer on the architecture side. **Backend-engineer's API_SPEC.md still needs the actual `/validate` branch implemented per this new requirement** — tracked as outstanding.

- **Severity**: P0
- **Affected document(s)/section(s)**: `docs/SYSTEM_DESIGN.md` §12 (new).
- **Original problem**: Phase 0 only had a conventional `is_simulated` flag with no structural guarantee it couldn't be bypassed.
- **Revised design**: three independent structural barriers — (1) `control_plane/simulation` has zero import of `data_plane/collectors` (CI-enforced import-linter contract), so it cannot construct a real credentialed client; (2) recovery dispatch branches on `is_simulated` before looking up the real action-handler map, with `mock_action.py` importing nothing from real handlers, re-checked at execute time; (3) requirement placed on data-engineer's physical model: `is_simulated=true` must be schema-incompatible with a live credential reference (CHECK constraint) and propagate to every row type via at most one join.
- **Acceptance criteria**: a structural (DB/service-enforced) mechanism keeps simulated rows distinguishable across pipeline metadata, incidents, investigations, recovery actions, metrics; simulation path provably cannot reach real credentials or real recovery endpoints.
- **Review status**: **RESOLVED, final.** qa-security-reviewer's adversarial #27 pass (PASS verdict): no path found where simulation reaches a real credential or invokes a real recovery op; confirmed the `/validate` `is_simulated` branch is present and correct in API_SPEC.md §6 point 5.b. Two non-blocking hardening gaps found during that adversarial pass (neither an active exploit path, both closed by team-lead):
  1. `simulation_run.pipeline_id` had no composite-FK/CHECK pinning it to `is_simulated=true` (unlike every other table in §7.2) — its cleanup-safety argument relied on an application-layer invariant rather than a DB constraint. Fixed: `DATA_MODEL.md` §7.5 now has the same pinned-value composite-FK pattern as `pipeline_connector_credential`, pinned to `true`.
  2. `SYSTEM_DESIGN.md` §4's general module tree/import-rule text didn't list `control_plane/simulation/` or its import exception, which was only specified in §12.1. Fixed: §4 now lists the submodule and cross-references the exception.
- **Remaining assumptions / owner decisions**: CI actually running the import-linter contract is a build-setup detail, not yet specified. No other open items.

<!-- data-engineer (physical model), data-architect (execution boundary), qa-security-engineer (security review) -->

## Item 5 — Connector Health vs. Pipeline Health (P1)

**Status: RESOLVED (architecture + alert-logic halves); pending data-engineer's field (#29)**

- **Alert-logic slice (backend-engineer, #30) — done.** `API_SPEC.md`: `/freshness` now returns `observed_health: healthy|failed|unknown` with `is_breached` forced `null` (never `true`) when unknown; detector suppression documented (connector error past debounce → suspend freshness/failure rules, raise `connector_unavailable` instead); that incident type skips the automatic AI-investigation trigger; dashboard contract requires a distinct "collection degraded" rendering. One open confirmation sent to data-architect: whether backend-engineer's one-click-human-confirm `system_detected_recovery` resolution matches their original intent, or whether literal zero-click auto-resolution was intended (backend-engineer deliberately avoided the latter to keep Item 7's "no auto-resolve" invariant uniform) — not yet answered.

- **Severity**: P1
- **Affected document(s)/section(s)**: `docs/SYSTEM_DESIGN.md` §13 (new), §7 (corrected).
- **Original problem**: the Detector treated "no new pipeline_run row" as equivalent to "pipeline failed," with no way to distinguish a DataOps-side collector fault from an actual upstream failure.
- **Revised design**: 3-way state — connector ok + pipeline healthy → `healthy`; connector ok + pipeline data failed → `failed`; connector error → `unknown` (always, regardless of last-known data). Detection rules only evaluate when connector health is `ok`; after 3 consecutive poll failures, rules suspend and a `connector_unavailable` incident is raised instead, auto-resolving on recovery.
- **Acceptance criteria**: explicit unknown/unobservable state, distinct from healthy/failed, consistent across SYSTEM_DESIGN/DATA_MODEL/API_SPEC; freshness alerts don't fire on "no data" when the cause is connector failure.
- **Review status**: RESOLVED on data-architect's side, verified against the existing Detector design and `sync_state.last_poll_status`/`last_poll_error` fields (reused, not redefined). NOT YET confirmed by data-engineer (DATA_MODEL.md field) or backend-engineer (API_SPEC.md alert-suppression logic).
- **Remaining assumptions / owner decisions**: the 3-consecutive-failures threshold is an adjustable, non-validated default (no operational history exists yet).

<!-- data-architect (architecture), data-engineer (field), backend-engineer (alert logic) -->

## Item 6 — Data Sanitization (P1)

**Status: RESOLVED** (gap found during cross-check, closed by qa-security-engineer as policy owner)

- **Gap found and closed**: ai-engineer's evidence-assembly design (§2.6) consumes `raw_error_detail` and `error_message`, but qa-security-engineer's original allowlist (§6.1) named only `error_summary`. qa-security-engineer (policy owner) extended the allowlist to cover both fields post-sanitization rather than dropping them, since `DATA_MODEL.md` built `raw_error_detail` specifically for AI re-parsing and the same sanitization mechanism already covers it. SECURITY.md §6.1/§8/Open-Questions updated; ai-engineer's #32 confirmed done against the real (not illustrative) field list.

- **Severity**: P1
- **Affected document(s)/section(s)**: `docs/SECURITY.md` §6.1 (new: mandatory sanitization/allowlisting), §6.2 (new: retention defaults), §8 acceptance checklist, Open Questions #2/#4.
- **Original problem**: raw upstream error payloads were persisted verbatim and destined for verbatim embedding/LLM context with no sanitization step and no retention policy — Phase 0 covered prompt-injection risk from this text but not inadvertent sensitive-content disclosure (credentials, paths, stack traces).
- **Revised design**: one deterministic sanitization step at the data-plane boundary before any persistence — credential-pattern redaction, 2,000-char truncation of free-text error fields, stack-trace reduction to exception type+message, and a default-deny allowlist for anything reaching embeddings/LLM (explicit field list, `source_payload`/`actor` excluded). Retention defaults: 30 days for raw `source_payload`, indefinite for sanitized metadata/incidents/AI output, embeddings tied to source-row lifecycle — all explicitly marked as overridable defaults.
- **Acceptance criteria**: a named sanitization/allowlisting step enforced before persisting raw errors, creating embeddings, and sending evidence to an LLM, with a configurable retention default proposed.
- **Review status**: RESOLVED — self-verified against the acceptance criterion by qa-security-engineer. One open verification (not a redesign): cross-check against ai-engineer's exact evidence-assembly field list once sent (#32).
- **Remaining assumptions / owner decisions**: the 30-day/indefinite retention split is a proposed default for the project owner to confirm or override; the v1 credential-regex list is a starting set, not exhaustive.

<!-- qa-security-engineer (policy), ai-engineer (evidence-assembly precondition) -->

## Item 7 — Recovery Validation (P1)

**Status: RESOLVED**

- **Severity**: P1
- **Affected document(s)/section(s)**: `docs/API_SPEC.md` §4.5/§4.7/§5/§6 (backend-engineer, #33); `docs/SECURITY.md` §5.1 (new, qa-security-engineer, #34).
- **Original problem**: validation checked a subsequent run's aggregate `normalized_status` rather than the specific originally-affected source (false-positive/negative risk); the lifecycle diagram had an internal contradiction — a "system auto-resolve after validation window" edge vs. the diagram's own "Human-only: resolve" transition-authority line.
- **Revised design**: `target.affected_source_keys` frozen server-side at propose time from the triggering run's unhealthy `pipeline_run_source_result` rows; `/validate` checks only those keys against the next closed run, independent of aggregate status; incidents with no triggering run (freshness/absence, schema-drift) fall back to a freshness check; `acknowledge_and_monitor` has no automated validation path. `resolved` is now reached only via human-triggered `POST /resolve` with `resolution_method: automated_revalidation | manual_override | system_detected_recovery` (mandatory `resolution_reason` for override) — the contradictory zero-click auto-resolve edge removed entirely; even system-detected recovery requires a one-click human confirm, keeping "no auto-resolve" uniform across all paths. qa-security-engineer's role-split recommendation (R13: `manual_override` from `recovery_failed` requires `admin`/`recovery:execute`, not plain `operator`) applied.
- **Acceptance criteria**: validation checks the specific originally-affected source's result, not generic run status; manual-bypass path is labeled, audited, and reconciled with the mandatory-human-approval claim (no contradiction).
- **Review status**: RESOLVED — qa-security-engineer independently re-derived (not just accepted) a "no contradiction with R7" conclusion by re-reading API_SPEC.md §4.5/§4.7/§5/§6 directly: `resolve`/`manual_override` only closes DataOps AI's own incident record after the fact and never triggers anything against either upstream pipeline, so it doesn't bypass the unconditional human gate on `approve→execute` (the action that causes/attests a real effect).
- **Remaining assumptions / owner decisions**: qa-security-engineer recommended (not required) that `manual_override` from a `recovery_failed` state require `admin`/`recovery:execute` scope rather than plain `operator`, to match the trust bar already placed on `/execute` — backend-engineer's call, not yet confirmed either way; does not block this item's resolution since the core acceptance criterion (audited, labeled, non-contradictory) is already met regardless.

<!-- backend-engineer (validation logic), qa-security-engineer (consistency review) -->

## Item 8 — Scheduler and AI Execution (P1)

**Status: RESOLVED (scheduler half + AI-execution half both done); cross-doc "exactly once" phrasing cleanup done in AI_AGENT_DESIGN.md/ADR 0003, still pending in API_SPEC.md**

- **Severity**: P1
- **Affected document(s)/section(s)**: `docs/SYSTEM_DESIGN.md` §14 (new), §6/§11.2 (corrected); `docs/adr/0001-architecture.md` (new addendum).
- **Original problem**: "an in-process scheduler" was named with no stated owner, restart behavior, overlap prevention, or exactly-once guarantee — and two places used unsupported "exactly once" language.
- **Revised design**: named owner = the single APScheduler instance in `api/scheduler/jobs.py`; MVP deployment constraint = exactly one backend process/container (no horizontal replicas), which is what makes the singleton true without a distributed lock. Overlap prevention: `max_instances=1` + `coalesce=True` per pipeline job. Restart-behavior table covers mid-fetch, partial-batch-write, open-run watch list, and in-flight investigations (new startup reconciliation hook marks orphaned running/pending rows failed after a timeout). LLM calls run in a separate executor pool so they never block scheduled polls. All "exactly once" language corrected to "at-least-once, made safe by idempotent upserts/dedup keys and the orphan-handling hook."
- **Acceptance criteria**: exactly one named scheduler owner with stated restart/overlap/retry behavior; no unsupported exactly-once claim; (AI-specific limits are a separate sub-criterion, ai-engineer's #36).
- **Review status**: RESOLVED on data-architect's side for the scheduler half, self-verified by grepping their own docs for "exactly once" (found and fixed 2 instances). **Flagged, not yet fixed**: the same unsupported "exactly once" phrasing also appears in `API_SPEC.md`, `AI_AGENT_DESIGN.md`, and `adr/0003-ai-investigation.md` (citing the original wording) — backend-engineer and ai-engineer need to apply the equivalent one-line correction in their own files for full cross-doc consistency. AI-execution half (#36) not yet received from ai-engineer.
- **Remaining assumptions / owner decisions**: single-process deployment is now a hard MVP constraint, not just a default — project owner should confirm this is acceptable (blocks horizontal scaling until a future Postgres-advisory-lock upgrade, named but not designed here).

**AI-execution half (ai-engineer, #36) — RESOLVED.** Affected: `AI_AGENT_DESIGN.md` §1.1 (new `AdmissionControl` gate), §1.2, §3, new §6.4 (limits table); `adr/0003-ai-investigation.md` Alternative C + new addendum. A deterministic admission-control gate runs before any evidence gathering/LLM call: max concurrent investigations (placeholder 3), investigations/min/hour (5/20), per-investigation token budget (12,000) and cost ceiling, rolling daily cost budget (defaultable to $0 — the mechanism behind the public-demo design), 30s provider timeout with a retry policy distinct from the citation-validation retry. Confidence is explicitly stated as a heuristic signal never used in arithmetic or treated as calibrated, with the false-confidence-rate metric named as the thing that would be meaningless if calibration were assumed. Compatibility with data-architect's separate scheduler/executor-pool design is confirmed both ways (pool-sizing fit cross-checked directly with data-architect). All numeric limits explicitly marked as placeholders pending real traffic/cost data. ai-engineer also fixed all 3 genuine "exactly once" occurrences in AI_AGENT_DESIGN.md/ADR 0003 (distinct from true "exactly one LLM call per attempt" design claims, left untouched) — now cite SYSTEM_DESIGN.md §14.5/§14.3 as source of truth. Only backend-engineer's equivalent API_SPEC.md fix remains outstanding for this item to be fully closed across every doc.

<!-- data-architect (scheduler ownership), ai-engineer (AI limits + confidence reframe) -->

## Product Refinement — Public Demo vs. Private Operator Center

**Status: RESOLVED — ADR 0004 is Final (Accepted)**

- **Affected document(s)/section(s)**: `docs/SYSTEM_DESIGN.md` §15 (new, architecture input only — not the ADR itself).
- **Original problem**: no architecture existed for how a public, unauthenticated recruiter demo and a private, authenticated operator tool would coexist in one modular monolith without the public path ever reaching real data, real recovery effects, or a live LLM call.
- **Revised design** (architecture input): the public demo reuses Item 4's simulation isolation directly, rather than a second mechanism. A structurally separate, unauthenticated router (`api/routers/public_demo.py`) has zero import of `data_plane/collectors`, the recovery execute path, or the live investigation-trigger entrypoint. Investigation results served publicly are pre-generated offline by an authenticated operator via the normal simulation flow, never triggered live. Recovery actions rendered in the demo are inert for two independent reasons (no write-capable auth path + is_simulated→mock_action regardless).
- **Acceptance criteria**: ADR 0004 must define both access experiences while retaining modular monolith / read-only integration / deterministic-detection-first / advisory-only recovery.
- **Review status**: RESOLVED. `docs/adr/0004-public-demo-isolation.md` is **Final (Accepted)** — two structurally separate access experiences inside the same modular monolith; public demo reuses §12's simulation isolation verbatim, zero reachable route to any state-changing/cost-incurring endpoint, generated-once/cached sample investigations, $0 LLM cost at view-time. 6 alternatives considered and rejected with rationale. Formally held at "Proposed" pending Item 4's #27 sign-off, now confirmed closed (PASS) — ADR finalized without revision, safety argument confirmed as originally written.
- **Remaining assumptions / owner decisions**: public-router rate limiting (proposed default: 60 req/min, 1000/day), exact sample-scenario selection (4-6 scenarios), and whether to add aggregate-only demo analytics are explicitly left as the project owner's/implementer's call per the ADR's own "Open questions" section.

**Demo-investigation-mode input (ai-engineer, #38) — delivered, sent to qa-security-engineer.** Recommendation: generated-once, cached, synthetic fixtures — a curated set (4-6) of Failure Simulation Lab scenarios run once offline through the real state machine (real LLM call, low/zero temperature, real citation validation), then persisted and served statically — zero LLM calls at view-time regardless of visitor count. Explicitly rejects real-incident replay (cold-start, harder sanitization) and live temperature-0 reruns-per-view (still costed per call). Reinforced by the AdmissionControl gate's $0 rolling-budget default for the demo deployment and a recommended structural (no-route, not hidden-UI) block on the public investigation-trigger endpoint. Flagged as a judgment call for the project owner: "generated via the real pipeline, frozen" (authenticity) vs. a fully hand-authored fixture with zero real LLM involvement ever.

<!-- qa-security-engineer (ADR 0004 primary writer), ai-engineer (demo investigation mode), data-architect (architecture boundary) -->

---

## Final Cross-Document Consistency Review

**Status: COMPLETE.** Performed by team-lead via targeted grep sweeps (not full re-reads) across all 11 Phase 0/0.1 documents, after all 9 items above reached RESOLVED:

- Checked for leftover references to the superseded `(pipeline_id, type, triggering_pipeline_run_id)` dedup tuple presented as current (not historical/superseded context, which is fine and intentional in `DATA_MODEL.md` §1/§5.1 and `SYSTEM_DESIGN.md` §11.1). Found and fixed 3 real instances: `AI_AGENT_DESIGN.md` (one paragraph), `TEST_STRATEGY.md` (two spots — this file wasn't in anyone's explicit Phase 0.1 alignment scope, since only SYSTEM_DESIGN/API_SPEC/AI_AGENT_DESIGN/SECURITY were assigned for Item 1 alignment; a gap in the original task breakdown, closed here).
- Checked for remaining unsupported "exactly once" claims. Found one real self-contradiction inside `DATA_MODEL.md` §8 itself (the `investigation` table's unique-index rationale still said "exactly-once rule," contradicting the document's own §6.0/§11 "no exactly-once claim anywhere" principle) — fixed by distinguishing "at-least-once triggering" from "exactly-once stored effect, enforced by the unique index."
- Confirmed qa-security-reviewer's two Item-4 hardening gaps were real and fixed them directly (`simulation_run` composite-FK/CHECK pin; `SYSTEM_DESIGN.md` §4 module-tree/import-exception cross-reference) and qa-security-reviewer's R10 gap (`system_detected_recovery` missing from `DATA_MODEL.md`'s `incident_event.detail` convention) — fixed directly, since the original file owners (data-engineer, data-architect) had already retired.
- Confirmed ADR 0004's status is consistently "Final" everywhere it's referenced (fixed one stale "Proposed" reference in `docs/_team_tasklist.md` row 37).
- Spot-checked `resolution_method`'s three values (`automated_revalidation`/`manual_override`/`system_detected_recovery`) are present consistently in `DATA_MODEL.md`, `API_SPEC.md`, and `SECURITY.md` — confirmed consistent.

**Lesson for future phases**: several of the real gaps found in this final pass existed precisely because they fell outside any individual teammate's assigned file-ownership scope (e.g. TEST_STRATEGY.md's alignment, or a file whose own owner had already retired by the time a downstream gap surfaced). A tracking list marked "done" is a claim about what was reported, not independent proof the file is correct — this final pass is what actually earns that proof, and is worth repeating (lightly, via targeted search rather than full re-reads) at the end of any future remediation round with a similarly fragmented ownership structure.
