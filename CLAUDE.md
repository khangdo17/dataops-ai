# CLAUDE.md

Guidance for Claude Code sessions working in this repository.

## Project

DataOps AI — see `README.md` for the overview and `docs/` for the full design. Phase 0 (architecture/planning) and Phase 0.1 (independent architecture review remediation — see `docs/ARCHITECTURE_REVIEW.md`) are both complete; Phase 1 (project foundation: auth, health, migrations `0001`, Compose, CI) and Phase 1.1 (foundation hardening + zero-cost deployment *design*, ADR 0006–0008) are merged to `main` (PR #1, CI green); Phase 2 (metadata integration, ADR 0009/0010) is merged to `main` (PR #2, CI green); Phase 3 (incident detection and lifecycle on synthetic data, ADR 0011) is merged to `main` (PR #3, CI green); Phase 4 (AI investigation + RAG, ADR 0012, `docs/PHASE4_CONTRACT.md`, offline providers + synthetic fixtures only) is open as PR #4 on `feature/phase-4-ai-investigation` (CI green, not merged), with Phase 4.1 (retrieval tuning, resumable live-evaluation runner, `docs/LIVE_EVAL_RUNBOOK.md`) and Phase 4.2 (end-to-end evaluation on a shared core, frozen gen3/ret3 sets, `docs/LIVE_EVAL_PLAN_42.md`) on the same branch; one owner-run live evaluation (`live-eval-1`, 0.015920 USD) is recorded in `eval/LIVE_EVAL_REPORT.md` and missed three thresholds; Phase 4.2's live plan is not approved; nothing is deployed. Never run backend tests against the evaluation database (`dataops`); use `dataops_test`. See `docs/PHASE1_CONTRACT.md`, `docs/LOCAL_DEVELOPMENT.md`. Migrations and the generated OpenAPI are the executable source of truth; design docs/ADRs explain them. Before writing code, read `docs/SYSTEM_DESIGN.md`, `docs/DATA_MODEL.md`, `docs/API_SPEC.md`, and `docs/adr/0004-public-demo-isolation.md` — they are the authoritative source of truth for structure, not this file.

## Hard rules (do not violate without explicit user approval)

- This repo (`dataops-ai`) is the only one to modify. `air-quality-monitoring-platform-main`, `vietnam-market-pulse-main`, and `khangdo-portfolio-main` (sibling directories) are read-only references — never edit, execute, or install dependencies in them.
- DataOps AI must never become a runtime dependency of the two pipelines it observes. All integration is pull-based, read-only polling (`docs/adr/0002-metadata-integration.md`) — no webhooks requiring upstream changes, no write access to either pipeline's database.
- Deterministic detection always runs before any LLM call. The AI investigates already-detected incidents; it never detects them.
- Recovery is advisory-only until a future, separately-ADR'd decision changes that. No code path may give the AI/Intelligence Plane the ability to call `/recovery-actions/*` directly — approve and execute are always separate, human-gated steps.
- Never fabricate benchmark numbers, performance claims, or test results. If something is unmeasured, say so explicitly (see how `docs/TEST_STRATEGY.md` and `docs/AI_AGENT_DESIGN.md` separate "design" from "measured").
- Never claim "exactly-once" for anything in this system unless naming the specific DB constraint that makes it true (e.g. the `investigation` table's partial unique index). The sync/polling/scheduling/investigation-triggering layers are all at-least-once, made safe by idempotent upserts and dedup keys — a Phase 0.1 review found and corrected several false exactly-once claims across docs; do not reintroduce the pattern.
- Simulated data (Failure Simulation Lab) must be **structurally** distinguishable from real data — a database-enforced composite-FK pin to `is_simulated`, not just an application-layer convention or a UI label (`docs/DATA_MODEL.md` §7). `pipeline_connector_credential` is additionally `CHECK`-constrained to exclude simulated pipelines entirely.
- The public recruiter demo (`docs/adr/0004-public-demo-isolation.md`) reuses this same simulation isolation verbatim — it must never get its own, second isolation mechanism. The public demo router must have zero import of `data_plane/collectors`, the recovery execute path, or the live investigation-trigger entrypoint; all sample investigations are pre-generated offline and served statically, never a live LLM call per view.
- Credentials: DataOps AI holds exactly two read-only external credentials (one per source pipeline) plus full control of its own database. Never use or suggest a `service_role` key against either upstream Supabase project.
- MVP is a hard single-process deployment constraint (`docs/SYSTEM_DESIGN.md` §14) — the in-process scheduler is a true singleton only because of this; do not introduce horizontal replicas without a separately-designed distributed-lock upgrade.

- Deployment budget is **$0/month** (ADR 0006): never provision paid resources; do not provision or deploy anything without explicit approval. Auth is never weakened for hosting convenience (no `SameSite=None`, no wide cookie `Domain`, no wildcard CORS); `APP_ENV=prod` config validation stays.
- Exactly one scheduler owner per deployment (`SCHEDULER_MODE=local|external`, ADR 0007); jobs are idempotent functions in `dataops_ai/jobs/` run under a per-job advisory lock; planes never import `jobs/` or `api/`. Do not add a keep-alive pinger.
- OpenAI is the preferred LLM/embedding provider (ADR 0008) behind the provider abstraction; never request, commit or log an API key; the public demo has zero live LLM path.

- Real upstream access is off by default and needs separate owner approval: `CONNECTOR_MODE=fixture`, `ALLOW_UPSTREAM_ACCESS=false`, `COLLECTION_ENABLED` guards; never request, store or log upstream credential values (DB holds env-var *names* only). The scheduled-collection workflow stays disabled (`schedule:` commented out) until approved; no keep-alive workflows.

- AI plane (ADR 0012): investigations are operator-triggered only, never automatic; live OpenAI needs the explicit gates (`LLM_PROVIDER=openai`, `LLM_LIVE_ENABLED`, key in env, price row, budget) and defaults to off with budget 0; reserve worst-case cost atomically before any provider call and fail closed; only `providers/openai_client.py` imports `openai` (R10); the AI plane never changes incident state (R11); retrieved/evidence text is untrusted data; every stored hypothesis must cite evidence ids that exist; confidence is a heuristic, not a probability; synthetic incident history is labelled and never mixed into real corpora; the live evaluation is deferred until the owner approves.
- Incidents: severity/threshold values live in `detection_rule_config`/pipeline columns, never in detector code; no `datetime.now()` in `control_plane/` (inject the clock); only `run_stuck` may auto-resolve (DB CHECK); `incident_event` is append-only and every state change needs a same-transaction event; the detector never imports collectors (R9) and never treats missing data or connector failure as recovery.

## Architecture (see `docs/SYSTEM_DESIGN.md` for full detail)

Modular monolith: FastAPI backend, Next.js/TypeScript frontend, one PostgreSQL (+pgvector) instance. Three internal planes with a one-directional dependency Intelligence → Control → Data, enforced by import boundaries:

- `data_plane/` — collectors (one per pipeline), normalizer, repository layer (sole SQL issuer).
- `control_plane/` — registry, data quality, detection, incident lifecycle, recovery, simulation. `control_plane/simulation/` must never import `data_plane/collectors` (CI-enforced).
- `intelligence_plane/` — RAG retrieval, investigation state machine; must remain fully optional.
- `api/routers/public_demo.py` — unauthenticated, structurally separate from the private API; see the public-demo rule above.

Canonical entities (`docs/DATA_MODEL.md`, the single authoritative model — align other docs to it, never redefine): `pipeline`, `source`, `pipeline_connector_credential`, `pipeline_run`, `pipeline_run_source_result`, `sync_state`, `incident` (non-null `dedup_key`, not the old nullable-FK tuple), `incident_event`, `investigation` (first-class table, not a jsonb blob), `knowledge_base_document`/`chunk`, `recovery_action`, `recovery_audit_event`, `simulation_run`.

Explicitly rejected, and not to be reintroduced without a new ADR: Kafka, Kubernetes, microservices, a dedicated vector database, Celery/a task broker, a general agent orchestration framework (LangGraph/CrewAI) for AI investigation.

## Open questions pending the project owner

See `docs/PRD.md` §6 for the full list (credential provisioning, hosting target, auth model, freshness-SLA threshold, data retention, etc.). Do not silently resolve these — flag them when they become implementation-relevant.

## Working conventions

- Every new design decision of consequence gets an ADR in `docs/adr/`, following the existing `000N-title.md` pattern (context, decision, alternatives considered, consequences, status).
- Keep `docs/ROADMAP.md`'s phase structure as the implementation sequence unless the user explicitly reprioritizes.
- Do not commit or push without explicit user approval in each instance.
