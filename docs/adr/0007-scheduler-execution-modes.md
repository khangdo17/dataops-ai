# ADR 0007 — Scheduler execution modes (local vs. external)

**Status:** Accepted for Phase 1.1 (foundation built; no collectors/detection exist yet).

## Context
`SYSTEM_DESIGN.md` §14 specifies an in-process APScheduler singleton. A free Render service sleeps after 15 minutes, so an in-process scheduler would not run in the free cloud topology. GitHub Actions cron can run independently of the API but is best-effort (see ADR 0006).

## Decision
`SCHEDULER_MODE` ∈ `off | local | external`, **mutually exclusive** and enforced in three places:
1. **Backend startup** (`api/scheduler/local.py`): starts APScheduler only for `local`; `off`/`external` start nothing (tested).
2. **Job CLI** (`python -m dataops_ai.cli jobs run NAME`): refuses an unattended run unless `SCHEDULER_MODE=external`; `--manual` is an explicit operator override (exit code 2 = refused).
3. **Database**: `jobs/runner.run_job` takes a per-job Postgres advisory lock (`pg_try_advisory_lock`, key = sha256 of job name). A second concurrent run of the same job — from any trigger — returns `skipped_locked` instead of running (tested against real Postgres). The lock needs a direct connection (`DATABASE_URL_DIRECT`), is released on connection close, and so survives crashes.

Jobs live in `dataops_ai/jobs/` (registry + runner + CLI wiring). A job is a plain idempotent function `(session_factory) -> dict`; it neither knows nor cares who triggered it. Planes may not import `jobs/` or `api/` (checker rule R8). Phase 1.1 ships one real job, `purge-expired-refresh-tokens` (Phase 1 tables only), to exercise the framework. Phase 2 registers collectors, Phase 3 detection, through the same registry.

## Semantics preserved
- **Single ownership:** one mode at a time per deployment; MVP stays single-process.
- **Concurrency control:** advisory lock per job + `max_instances=1`/`coalesce` locally.
- **Idempotency / at-least-once:** the runner never retries internally; a failed or dropped run is repeated by the next trigger. No exactly-once claim; safety comes from idempotent upserts and dedup keys defined in `DATA_MODEL.md` (e.g. the incident `dedup_key`).
- **Checkpointing / restart:** collectors (Phase 2) advance `sync_state` transactionally (`DATA_MODEL.md` §6.2); a killed run leaves the previous checkpoint, so a rerun resumes. Phase 1.1 builds none of this.
- **Simulation isolation:** jobs are registered by name with no implicit access to collectors from `control_plane/simulation/` (rule R4 stays enforced); the real-collector job and the simulation job will be separate registry entries.

## External-mode shape (design; workflow not added yet)
A scheduled GitHub workflow runs `uv run python -m dataops_ai.cli jobs run <name>` with secrets `DATABASE_URL`, `DATABASE_URL_DIRECT`, `SCHEDULER_MODE=external` (and, in Phase 2, the two read-only upstream credentials). One workflow per cadence; `concurrency:` group per job to avoid piling up delayed runs, in addition to the DB lock. Not added now because there is nothing real to schedule and adding cron to the repo would start consuming Actions minutes and Neon compute.

## Trade-offs (external mode)
Delays of minutes to hours and occasional dropped runs are documented GitHub behavior, so scheduled freshness is best-effort: set the freshness SLA (PRD open question) to at least 2× cadence plus worst-case delay, and treat a missed window as `unknown`, not `failed`, consistent with `SYSTEM_DESIGN.md` §13. Each run pays a Neon wake-up (and its 5-minute suspend tail), runner setup time (~1 min), and counts toward Neon CU-hours (ADR 0006). Public repos auto-disable schedules after 60 days of no activity; a keep-alive is required. Local mode has none of these costs but only exists while the dev machine runs.

## Alternatives considered
Always run both and rely on the lock (rejected: double work, ambiguous ownership); a pinger to keep Render awake (rejected, ADR 0006); Celery/queue (explicitly rejected project-wide).
