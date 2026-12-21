# ADR 0009 — Phase 2 metadata-integration decisions

**Status:** Accepted for Phase 2 (owner decisions of 2026-12-21).

## Context
Phase 2 builds the Data Plane per `DATA_MODEL.md` §3/§6 under the $0 deployment constraints of ADR 0006/0007, with no real upstream access or credentials available during development.

## Decisions
1. **Read-only API; registry by CLI.** Registry state is created and changed only by idempotent CLI commands (`registry seed|list|set-freshness|set-connector|set-credential-ref`). No `POST/PATCH/PUT` registry endpoints exist in Phase 2; the `API_SPEC.md` §4.2 write endpoints are deferred, not cancelled.
2. **Freshness threshold is data, not code.** New column `pipeline.freshness_threshold_seconds` (not in the original `DATA_MODEL.md` §3; recorded there as a Phase 2 addition). Provisional defaults: Market Pulse 4500 s (75 min), Air Quality 7200 s (120 min), chosen because a 30-minute sampling cadence cannot resolve a 15-minute declared schedule; thresholds must exceed cadence plus worst-case scheduler delay (ADR 0007). Revisit after measuring.
3. **Cadence 30 minutes, one combined job.** `collect-metadata` runs both collectors in one execution to pay one runner start and one database wake-up (ADR 0006). 15 minutes is not considered before resource use is measured; Phase 2 can only measure local rows/queries/wall time, **not** Neon CU-hours.
4. **Credentials are references.** `pipeline_connector_credential.secret_reference` holds an environment-variable name (regex-constrained), resolved at call time from process env or GitHub Secrets. Allowed kinds are read-only only; `service_role` is unrepresentable (DB `CHECK` + validation).
5. **Fail-safe connector modes.** `CONNECTOR_MODE=fixture` (default) never touches the network; `http` requires `ALLOW_UPSTREAM_ACCESS=true` and a non-placeholder project ref; `COLLECTION_ENABLED=false` makes jobs no-ops. Real upstream access therefore needs three deliberate changes and a separate approval.
6. **Real-pipeline rows use placeholders** for `repo_url`/`supabase_project_ref` until the owner supplies real values; they are public metadata, not secrets, but unknown to this project.
7. **External scheduler workflow is shipped disabled.** `schedule:` is commented out; manual dispatch runs only a fixture rehearsal and can never reach production secrets (the production job additionally requires `github.event_name == 'schedule'` and a repo variable). No keep-alive workflow: the GitHub 60-day inactivity auto-disable is documented with a manual re-enable procedure. Protected-environment configuration is deferred to deployment approval, and future unattended runs must not need per-run approval.
8. **Simulation structure now, simulation lab later.** `is_simulated` columns, `UNIQUE(id,is_simulated)`, composite FKs and the credential `CHECK` are created in Phase 2 so isolation is database-enforced from the first run table; the stamping trigger and lab arrive in Phase 5.
9. **Connector health ≠ pipeline health** in storage and API: `sync_state.connector_health` is updated on every poll attempt; `/freshness` returns the three-way `observed_health` with `is_breached=null` whenever health is `unknown`.

## Alternatives considered
Registry write endpoints now (more surface, no consumer); thresholds as environment settings (invisible to the API/UI, not per pipeline); Supabase Realtime instead of polling (ADR 0002); a keep-alive pinger (rejected, ADR 0006).

## Consequences
Everything is verifiable locally with synthetic data; the real-upstream path exists but is unexercised against a real host until separately approved, so fixture-vs-reality shape drift is the main residual risk.

## Implementation notes and trade-offs (added at Phase 2 completion)
- **Per-source results are derived from each run row** by the normalizer (`DATA_MODEL.md` §6.6); the `Connector` protocol therefore has no separate per-source fetch.
- **Market Pulse `ended_at`**: first implemented as NULL; superseded by ADR 0010 (derived as `run_at + duration_ms`). Air Quality `duration_ms` is derived from its timestamps.
- **Watch list** is a query over a partial index (running/stuck, started within 3 days, ≤200 keys) mirrored into `sync_state.open_run_watch_list`; the DB query, not the jsonb, is authoritative.
- **Unchanged rows seen by a newer cycle get a sequence-only bump** so the stale-update guard stays effective; `synced_at` moves only on real change. A status-only change (e.g. `running`→`stuck` by clock) also triggers an upsert.
- **Connector errors are health signals, not job failures**: the job reports `ok` with `pipelines_connector_error` counters; an unexpected exception on one pipeline is isolated, the other pipeline still runs, then the job reports `failed`.
- **Rejected rows** (unparseable) are counted and the cursor still advances past them; they are never silently stored, and reconciliation will not recover a row that stays invalid.
- **Unverified against reality:** real PostgREST response shapes, pooled-connection (pgbouncer) behavior of advisory locks, multi-process concurrency (tests use real threads against one local Postgres), and Neon CU-hour consumption.
- **Fixtures are static**, so freshness shows *breached* in any demo (honest, but visually alarming).
