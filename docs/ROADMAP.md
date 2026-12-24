# DataOps AI — Roadmap

Phase 0 and Phase 0.1 are complete (this document is a deliverable of both). Phases 1–6 are planned, not started. No code has been written; no dependencies installed; no deployment performed.

## Incremental release structure

Per the independent architecture reviewer's product-refinement requirement, implementation is organized into **smaller incremental releases** rather than treating all six phases as one big-bang delivery — a working vertical slice before all planned modules. The Phase 1–6 structure below is retained (it still defines objectives/tasks/DoD per phase), but each phase is tagged with the release it belongs to, so a reader can see what ships together:

| Release | Scope | Phases |
|---|---|---|
| **v0.1 — Foundation & metadata collection** | Modular monolith skeleton, auth, both pipelines' metadata flowing into the canonical model | Phase 1 + Phase 2 |
| **v0.2 — Observability & incident detection** | Deterministic detection, incident lifecycle, dashboard observability views | Phase 3 |
| **v0.3 — AI investigation & evaluation** | Intelligence Plane, evidence-cited investigation, first real evaluation metrics | Phase 4 |
| **v1.0 — Public demo, failure simulation, portfolio release** | Failure Simulation Lab, advisory-only recovery, the public/private access split (`docs/adr/0004-public-demo-isolation.md`), deployment, portfolio integration | Phase 5 + Phase 6 |

This mapping is a first cut (`docs/PRD.md` §6, open question #12), not validated against real build velocity — a phase may itself be split into a smaller v0.1.x/v0.2.x cut once implementation starts, without changing this document's phase definitions.

## Phase 0 — Architecture & Planning ✅ Complete

- **Objective**: produce a verified, cross-reviewed architecture and design for the full platform before writing any code.
- **Deliverables**: `CLAUDE.md`, `README.md`, and 10 `docs/*.md` + 3 ADRs (all present in `docs/`), produced by a 5-agent team with exclusive file ownership and 3 cross-review passes (none found unresolved disagreements).
- **Definition of Done**: all 14 required files exist, cite verified source-file findings vs. explicit assumptions, and were cross-reviewed. Met — see the final Phase 0 report.
- **Risks surfaced**: Market Pulse's schema is entirely unverified (no SQL in its repo); several operational decisions (credentials, hosting, auth model) are left open pending the project owner, listed in `docs/PRD.md` §6.
- **Effort**: ~1 day (5 parallel teammates + consolidation).

## Phase 0.1 — Architecture Review Remediation ✅ Complete

- **Objective**: resolve an independent architecture reviewer's 8 findings (4 P0 blocking, 4 P1) plus a product-refinement requirement (public demo vs. private operator center), before Phase 1 begins.
- **Deliverables**: `docs/DATA_MODEL.md` rewritten as the single authoritative canonical model; `docs/SYSTEM_DESIGN.md`/`docs/API_SPEC.md`/`docs/AI_AGENT_DESIGN.md`/`docs/SECURITY.md` aligned to it; `docs/adr/0004-public-demo-isolation.md` (new, Final); `docs/ARCHITECTURE_REVIEW.md` (new) tracking all 9 items to resolution.
- **Definition of Done**: all 9 items (8 review findings + product refinement) resolved with acceptance criteria checked, not just self-reported — including a passed adversarial security sign-off on simulation isolation (`docs/ARCHITECTURE_REVIEW.md` Item 4). Met.
- **Risks surfaced**: the team working this phase hit a shared usage limit mid-task, requiring a mid-phase team reduction (5 teammates → 2 + lead); work was preserved and not restarted. Two real adversarial findings (a missing DB constraint, a missing cross-reference) were found during final review and fixed directly by the lead after the original file owners had already retired — a reminder that "done" status on a tracking list is not the same as independently re-verified.
- **Effort**: ~1 day (5-agent team, then reduced to 2 + lead after a usage-limit interruption).

## Phase 1 — Project Foundation (v0.1)

- **Objective**: stand up the modular-monolith skeleton with no business logic yet.
- **Tasks**: repo scaffolding (FastAPI app, Next.js app, Docker Compose, CI pipeline skeleton); Postgres schema migration for the full phase-tagged canonical model in `docs/DATA_MODEL.md` (Phase 1 migrates only its own entity group — auth/`operator_account` — per the model's explicit anti-speculative-tables design, not the whole schema at once); health-check endpoints; auth scaffolding (JWT issuance, roles, `recovery:execute` scope) per `docs/API_SPEC.md` §3; local dev docs.
- **Dependencies**: resolution of open questions #3 (credentials), #5 (hosting target) from `docs/PRD.md` §6 — at least provisionally, to avoid rework. (Public vs. login-walled is resolved — both experiences exist, per ADR 0004 — but the public demo router itself is a v1.0/Phase 5-6 deliverable, not Phase 1.)
- **Deliverables**: running `docker compose up` stack with empty-but-migrated DB, passing CI (lint + a smoke test), auth login/refresh flow.
- **Acceptance criteria**: a fresh clone + `docker compose up` produces a working backend+frontend+DB with no manual steps beyond `.env` population; CI green on an empty-feature PR.
- **Risks**: none architecture-specific; mainly standard setup risk.
- **Estimated effort**: 3–5 days.

## Phase 1.1 — Foundation Hardening & Zero-Cost Deployment Architecture ✅ (design + hardening; nothing deployed)

- Delivered: browser-verified auth flows against Compose, drift-checker negative tests, digest-pinned images, refresh-reuse refinement, readiness contract fixed (`not_ready`), job framework + scheduler modes (ADR 0007), prod config validation, deployment design (ADR 0006), OpenAI constraints (ADR 0008).
- **Not done / not claimed:** no cloud resources provisioned, nothing deployed, GitHub Actions workflow has not run on GitHub, no external-mode cron workflow added.
- Deployment target is now $0/month (Vercel Hobby + Render Free + Neon Free + GitHub Actions); free-tier limits (cold starts, 100 CU-hours, 15-minute cadence floor) constrain Phase 2–3 design: see ADR 0006.

## Phase 2 — Metadata Integration & Observability (v0.1) — implemented locally with synthetic data (merged)

Delivered: migrations `0002_registry`/`0003_runs_and_sync`, normalizer, fixture + HTTP connectors (HTTP never run against a real host), checkpointed/stale-guarded sync engine, bounded reconciliation, `collect-metadata`/`reconcile-metadata` jobs, registry CLI, read-only API (8 routes) and minimal UI with cold-start handling, external-scheduler workflow shipped **disabled**. **Not done:** real upstream integration, production scheduling, registry write endpoints, Neon measurements, incident detection (Phase 3). Contract and decisions: `docs/PHASE2_CONTRACT.md`, ADR 0009. The original Phase 2 task list below is retained for reference.


- **Objective**: implement the Data Plane per `docs/DATA_MODEL.md` and `docs/adr/0002-metadata-integration.md`.
- **Tasks**: per-pipeline Collectors (read-only Supabase REST), Normalizer (including the `richness`/`normalized_status` logic data-engineer and data-architect specified), `sync_state`/open-run watch list, daily reconciliation job, Pipeline Registry CRUD, observability endpoints and dashboard views (execution history, metrics, freshness).
- **Dependencies**: Phase 1; resolution of open question #1 (Market Pulse live schema/RLS) and #3 (actual credentials) — Phase 2 cannot be meaningfully tested against real data without these.
- **Deliverables**: both pipelines' run metadata visible in the DataOps AI dashboard within one polling interval of occurring; `docs/API_SPEC.md`'s observability endpoints implemented.
- **Acceptance criteria**: a real Air Quality and a real Market Pulse run each appear correctly normalized within one poll cycle; a manually-stopped collector for one pipeline has zero effect on the other (fault-isolation test from `docs/TEST_STRATEGY.md`).
- **Risks**: Market Pulse's unverified schema may force a mid-phase model revision; this is the single biggest schedule risk in the whole roadmap.
- **Estimated effort**: 5–8 days.

## Phase 3 — Data Quality & Incident Management (v0.2) — implemented locally with synthetic data (merged)

Delivered: migrations `0004_incidents`/`0005_detection_config`, deterministic detector (pure rules, injected clock, observation gate), incident lifecycle with DB-enforced dedup, append-only audit trail and same-transaction event trigger, `detect-incidents` job, operator CLI/config, 9 incident endpoints, minimal incident UI. Contract `docs/PHASE3_CONTRACT.md`, ADR 0011. **Not done:** AI investigation, recovery, simulation, column-signature schema drift, manual incident creation (`POST /incidents`), real-upstream tuning of thresholds. The original task list below is retained for reference.


- **Objective**: implement the Control Plane's detection and lifecycle logic.
- **Tasks**: deterministic Detector (schema-drift, freshness-SLA-breach once #6's threshold is set, stuck/partial/failed rules, the 3-way connector-health state so a DataOps-side collector fault is never misreported as a pipeline failure), Incident Lifecycle module (state machine, non-null `dedup_key` + uniform reopen-vs-new rule, idempotency constraint, `incident_event` audit trail with labeled `resolution_method`), incident management dashboard.
- **Dependencies**: Phase 2 (needs real normalized run data to detect against); resolution of open question #6 (freshness-SLA multiplier, now also covering the `connector_unavailable` debounce threshold) and #2 (Air Quality stuck-run ownership).
- **Deliverables**: incidents auto-created from real pipeline failures/staleness, visible and manageable (acknowledge/close/reopen) in the dashboard.
- **Acceptance criteria**: every failure-injection scenario in `docs/TEST_STRATEGY.md`'s catalog produces the documented expected incident, run against sandboxed fixtures; the DB-level idempotency constraint provably prevents duplicate incidents across repeated polls.
- **Risks**: detection thresholds tuned on assumption rather than real incident history initially — expect at least one tuning pass after real-world exposure.
- **Estimated effort**: 5–7 days.

## Phase 4 — AI Investigation & Evaluation (v0.3) — merged for MVP with exceptions (docs/PHASE4_ACCEPTANCE.md)

> **Deviation (ADR 0012, owner decision):** investigations are **operator-triggered only**; the earlier "every auto-created incident gets an investigation" is withdrawn. Detection never depends on the AI plane. Phase 4 is built and evaluated with offline providers and synthetic fixtures; live OpenAI use, and the live evaluation (suite D), need separate owner approval.

- **Objective**: implement the Intelligence Plane per `docs/AI_AGENT_DESIGN.md` and `docs/adr/0003-ai-investigation.md`.
- **Tasks**: evidence assembly, RAG corpora (runbooks, seeded incident history, known-limitations snapshot) and retrieval, the deterministic investigation state machine, pre-generation sufficiency gate and post-generation citation/confidence validator, structured-output storage, AI investigation dashboard view, evaluation dataset seeded from Phase 5's Failure Simulation Lab scenarios.
- **Dependencies**: Phase 3 (needs real incidents to investigate); Phase 5's simulation lab for a ground-truth eval set is a soft dependency (can start with hand-authored cases first, per `docs/AI_AGENT_DESIGN.md` §6).
- **Deliverables**: every auto-created incident receives a structured, cited investigation result within the design's latency budget; the Intelligence Plane is provably optional (can be disabled with zero effect on Control/Data, per the fault-isolation property in `docs/SYSTEM_DESIGN.md`).
- **Acceptance criteria**: 100% of stored hypotheses carry at least one evidence citation (enforced structurally, not just by convention); the asymmetry-enforcement test (Market Pulse-shaped thin evidence cannot produce high confidence) passes; citation-validity and false-confidence-rate metrics are measured for the first time (no numbers exist before this phase).
- **Risks**: real LLM behavior may require loosening or tightening the illustrative thresholds from Phase 0 (open question #9); cost/latency only become knowable once a provider is chosen (open question #10).
- **Estimated effort**: 7–10 days.

## Phase 5 — Failure Simulation & Controlled Recovery (v1.0) — MVP implemented (ADR 0013)

- **Objective**: implement the sandboxed Failure Simulation Lab and the advisory-only Recovery Orchestrator.
- **Tasks**: the 10-scenario injection catalog as runnable sandboxed fixtures, structural `is_simulated` isolation at the database level (composite-FK pinning on every simulation-adjacent table, not just an application-layer convention — the single highest-priority security test per `docs/TEST_STRATEGY.md`), the 3 MVP recovery actions with mandatory separate approve/execute steps and **per-source** post-recovery validation (checks the specific originally-affected source, with an explicit `is_simulated` branch so a simulated validation never polls a real connector), recovery timeline dashboard view, full audit log.
- **Dependencies**: Phase 3 (incident lifecycle) and Phase 4 (AI-recommended actions feed into recovery proposals) for the end-to-end flow; can be scaffolded earlier in isolation.
- **Deliverables**: a human can trigger a simulated failure, watch it get detected, investigated, and proposed for recovery, approve it, and see it validated — entirely in the sandbox, with zero possibility of the same code path reaching a real pipeline.
- **Acceptance criteria**: the structural test proving the Intelligence Plane has no code path to any `/recovery-actions/*` endpoint passes; a simulated incident can never produce a non-simulated recovery action (and vice versa) under test; every recovery execution has a complete, immutable audit trail.
- **Risks**: this phase carries the highest blast-radius-if-wrong of any phase (it is the one place where "safe by design" must be proven, not asserted) — budget real adversarial testing time, not just happy-path tests.
- **Estimated effort**: 6–9 days.

## Phase 6 — Testing, Benchmarking, Deployment & Portfolio Integration (v1.0) — static demo implemented (ADR 0014) and deployed 2026-12-24 (`docs/DEPLOYMENT.md`); no benchmarks, portfolio link pending

- **Objective**: close out all MVP-time acceptance criteria deferred from Phase 0/0.1, build the public demo router, deploy, and integrate into the portfolio.
- **Tasks**: the public-demo router (`api/routers/public_demo.py`, no shared import with real collectors/recovery-execute/live-investigation-trigger per `docs/adr/0004-public-demo-isolation.md`) and its pre-generated sample-investigation set; full E2E (Playwright) suite across all dashboard flows, including the public demo; the reliability/performance benchmarks designed (not run) in `docs/TEST_STRATEGY.md`; security review pass (credential rotation test, prompt-injection adversarial suite, secret-scrubbing check, public-demo rate-limiting from `docs/SECURITY.md`/ADR 0004); deployment to the chosen hosting target (open question #5) at `dataops.khangdo.dev`; link-up with `khangdo-portfolio-main`.
- **Dependencies**: all of Phases 1–5.
- **Deliverables**: a deployed, documented, portfolio-linked platform with measured (not estimated) performance and security results.
- **Acceptance criteria**: every "MVP-time" item in `docs/TEST_STRATEGY.md`'s and `docs/SECURITY.md`'s acceptance checklists is measured and recorded (pass/fail, with the actual number — no more "design, not measurement" caveats remaining).
- **Risks**: real deployment cost (open question #5) and real pipeline behavior under sustained observation may surface issues no document could predict — budget contingency time.
- **Estimated effort**: 5–8 days.

## Cross-Phase Notes

- **Free-tier constraints (Phase 1.1):** collectors are jobs in `dataops_ai/jobs/` runnable by either scheduler mode; cadence no tighter than 15 minutes; a missed run is `unknown`, not `failed`; the frontend needs a "waking the service" state (Phase 2 task); the public demo must not depend on the backend being awake (Phase 6).

- Every phase above explicitly carries forward the Phase 0 constraint that DataOps AI must never become a runtime dependency of either existing pipeline — this is re-verified, not just assumed, at the end of Phase 2 and again in Phase 6's security pass.
- ClickHouse, a dedicated vector DB, Celery, and an agent framework remain explicitly out of scope for all of Phases 1–6 as currently planned; `docs/adr/0001-architecture.md` and `docs/adr/0003-ai-investigation.md` name the volume/complexity conditions under which revisiting them would be justified.
- MVP is a hard single-process deployment constraint (`docs/SYSTEM_DESIGN.md` §14) — no horizontal scaling across any phase until a future Postgres-advisory-lock upgrade is separately designed.
- Structural `is_simulated` isolation (database-enforced, composite-FK pinned — `docs/DATA_MODEL.md` §7) is built once in Phase 5 and reused verbatim by the public demo in Phase 6/v1.0, per `docs/adr/0004-public-demo-isolation.md` — the public demo deliberately does not get its own isolation mechanism to avoid doubling the structural-guarantee surface this project has to keep correct.
