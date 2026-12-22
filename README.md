# DataOps AI

Centralized observability, deterministic incident detection, AI-assisted root-cause investigation, and human-approved controlled recovery for independent data pipelines — built as a read-only, zero-runtime-coupling platform.

**Status: Phase 0 (Architecture & Planning) and Phase 0.1 (Architecture Review Remediation) complete. No application code has been written yet.**

## What this is

DataOps AI observes two existing, independent pipelines:

- **Air Quality** (`air-quality-monitoring-platform-main`) — Python ingestion, hourly GitHub Actions schedule, Supabase Postgres.
- **Market Pulse** (`vietnam-market-pulse-main`) — Python ingestion, ~15-minute GitHub Actions schedule, Supabase Postgres.

It collects both pipelines' execution metadata **read-only** (pull-based polling, per `docs/adr/0002-metadata-integration.md`), detects incidents deterministically before any AI is involved, investigates incidents with an evidence-cited AI agent, and supports **advisory-only** human-approved recovery. If DataOps AI is down, both source pipelines keep running unaffected — this is a hard architectural requirement, not an aspiration.

## Architecture at a glance

Modular monolith (FastAPI + Next.js + one Postgres+pgvector), internally split into three planes with a one-directional dependency (Intelligence → Control → Data), enforced at the module-import level:

- **Data Plane** — per-pipeline collectors, normalizer, canonical metadata store.
- **Control Plane** — pipeline registry, deterministic detector, incident lifecycle, recovery orchestrator (advisory-only in MVP).
- **Intelligence Plane** — RAG retrieval + provider-independent LLM investigation agent; fully optional/disable-able.

Full diagrams and rationale: `docs/SYSTEM_DESIGN.md`.

## Documentation

| File | Contents |
|---|---|
| `docs/REPOSITORY_ANALYSIS.md` | Verified findings from the two source pipelines + the portfolio frontend |
| `docs/DATA_MODEL.md` | Canonical pipeline-metadata model + sync strategy |
| `docs/SYSTEM_DESIGN.md` | Architecture, diagrams, trade-offs, fault isolation |
| `docs/API_SPEC.md` | REST contracts, incident lifecycle state machine, auth model |
| `docs/AI_AGENT_DESIGN.md` | Investigation workflow, RAG design, hallucination prevention, evaluation |
| `docs/TEST_STRATEGY.md` | Test layers, failure-injection catalog, benchmarks |
| `docs/SECURITY.md` | Threat model, credential/auth review, LLM risk mitigations |
| `docs/PRD.md` | Scope, non-goals, open questions |
| `docs/ROADMAP.md` | Phases 1–6, each with objectives/tasks/acceptance criteria/DoD |
| `docs/adr/000*.md` | Architecture Decision Records |

## Hard constraints (carried through every phase)

- Zero new runtime dependency introduced into either source pipeline.
- Deterministic detection always precedes any LLM call.
- Recovery requires explicit, separate human approve + execute steps; MVP holds no write credential against either upstream pipeline.
- Real and simulated data are structurally and visually distinguishable everywhere in the platform.

## Target deployment

`dataops.khangdo.dev` (target, not yet deployed — hosting choice is an open question, see `docs/PRD.md` §6).

## Status
Phases 0, 0.1, 1, 1.1 merged to `main` (CI green); Phase 2 (metadata collection) is merged; Phase 3 (deterministic incident detection, lifecycle and a minimal incident UI, on synthetic fixtures) is merged (PR #3); Phase 4 (operator-triggered, budget-gated, evidence-cited AI investigation and RAG, built with offline providers and synthetic fixtures; live OpenAI disabled) is committed locally on a feature branch, not pushed. Nothing is deployed. Zero-cost deployment target and constraints: `docs/adr/0006-zero-cost-deployment.md`; scheduler modes: `docs/adr/0007-scheduler-execution-modes.md`; LLM cost controls: `docs/adr/0008-openai-provider-and-cost-controls.md`.

## Run locally (Phase 1)
`cp .env.example .env && docker compose up --build` → frontend http://localhost:3000, backend http://localhost:8000. Details: `docs/LOCAL_DEVELOPMENT.md`.
