# ADR 0010 — Phase 2 review: advisory-lock topology and Market Pulse run end time

Status: accepted (Phase 2 review). Amends ADR 0009 and DATA_MODEL §3.

## Context
The Phase 2 review raised two risks: (1) session-level advisory locks may be unsafe behind Neon's pooled (pgbouncer, transaction-mode) endpoint; (2) Market Pulse `ended_at` was left NULL.

## Decision 1 — locks need a session-stable connection
- Session advisory locks (`pg_try_advisory_lock` / `pg_advisory_unlock`) are taken by `jobs/runner.run_job` (per job) and by the sync engine (per pipeline) on the **lock engine**, which uses `DATABASE_URL_DIRECT` (unpooled) when set, else `DATABASE_URL` (ADR 0006).
- Behind a transaction pooler the lock may be taken on one server backend and the unlock land on another, leaking the lock so every later run reports `skipped_locked`. This is a documented PostgreSQL/pgbouncer incompatibility, **not reproduced here**: no pooler was run and no Neon endpoint was touched.
- New fail-closed guard `jobs/runner.pooled_url_reason`: `run_job` refuses (`failed: pooled_lock_connection`) when the lock URL host contains `-pooler`/`pooler.`, uses port 6543, or carries a `pgbouncer` parameter. It is a heuristic: a pooled endpoint with an unrecognizable name would pass. Operators must set `DATABASE_URL_DIRECT` to Neon's *direct* host in the scheduled workflow; the app/API may use the pooled URL.
- Leak recovery: a leaked session lock disappears when its server backend ends (idle backends are closed by Neon autosuspend/after the compute restarts); the lease column `sync_state.collector_lock_held_until` bounds how long the sync engine treats a pipeline as held after a crash.
- Not chosen: transaction-level `pg_advisory_xact_lock` (would require holding one transaction open across the upstream call and pagination, contradicting short transactions and per-page commits).

## Decision 2 — Market Pulse `ended_at` is derived
Upstream `pipeline/run.py` captures `run_at` at run **start** and inserts the `pipeline_runs` row only **after** the run finished, so a row implies completion and `ended_at = run_at + duration_ms` (NULL if duration is missing). This is *derived, not observed* (clock skew inside the upstream run is unmeasured). Reason: DATA_MODEL §8 keys the `freshness_sla_breach` incident on the last successful run's `ended_at`; with NULL it collapses to `'never'` for every episode. Air Quality keeps its observed `ended_at`. Content hashes change with this decision; no deployed data exists, so no migration is needed.

## Decision 3 — fixtures stay static
Fixture timestamps remain fixed so content hashes are deterministic. A demo therefore shows *breached* freshness; that is accurate for static data. No time-rebasing.

## Verified vs unverified
- Verified locally (real PostgreSQL 16, separate OS processes running the real CLI): concurrent workers converge to 55 rows with no duplicates; a lock held by another process makes `collect-metadata` skip; SIGKILL of the holder releases the lock and the next run succeeds; a held per-pipeline lock skips only that pipeline.
- Unverified: real PostgREST response shape (`Content-Range`, `Prefer`, numeric types, `null` vs missing keys, jsonb `sources` shape); upstream status vocabulary beyond what the sibling repos' code shows; clock semantics of upstream timestamps; Neon pooled/direct behavior; Neon CU-hours; upstream rate limits; read-only enforcement *by the upstream role itself* (we only send GET; a role that is actually read-only is an operator step before any real use).
