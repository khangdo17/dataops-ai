# Phase 3 — Frozen Contract (Data Quality & Incident Management)

Frozen at Phase 3 checkpoint 0. Changes need Team Lead sign-off. Rationale and the Phase 0.1 reconciliation: ADR 0011. Source design: `DATA_MODEL.md` §4–§5, `API_SPEC.md` §4.5/§5, `SYSTEM_DESIGN.md` §6/§11/§13. **Executable truth wins**: migrations and OpenAPI; `docs/schema/entities.json` and `endpoints.json` (already extended by the lead) are checked by `tools/drift/check_drift.py` and your migrations/routes must satisfy them exactly.

## 1. Ownership (exclusive)
- **Control Plane Engineer (CPE):** `backend/dataops_ai/control_plane/**` (new `detection/`, `incidents/`), `backend/dataops_ai/data_plane/**` additions (migrations `0004`, `0005`, `models/incidents.py`, `repository/incidents.py`, `repository/detection.py`, `registry_cli.py`), `backend/dataops_ai/jobs/**`, `backend/dataops_ai/cli.py`, and tests under `backend/tests/**/control_plane/`, `backend/tests/**/data_plane/`, `backend/tests/unit/test_jobs_unit.py`.
- **API & Frontend Engineer (AFE):** `backend/dataops_ai/api/routers/**`, `backend/dataops_ai/api/schemas/**`, router registration in `api/app.py`, `frontend/**`, tests under `backend/tests/**/api/`.
- **Team Lead:** everything else (`docs/**`, `docs/schema/*.json`, `.github/**`, `tools/**`, `tests/ci/**`, compose, `.env.example`, `pyproject.toml`, `api/config.py`, shared conftests). Need something from a lead file? One batched message. No commits, no pushes, never touch sibling repos, no network, no real credentials. Tests run on real local PostgreSQL (`DATABASE_URL`, `REQUIRE_DB_TESTS=1`).
- Plane rules: the detector and lifecycle live in `control_plane/` and may import `data_plane/` (repository, models) but **never** `data_plane/collectors`, `jobs/`, `api/` or `intelligence_plane/`. `jobs/` and `api/` may import `control_plane/`. The public-demo router stays untouched.

## 2. Vocabulary (use exactly these words in code, events, UI)
- **Condition cleared:** the detector has *affirmative evidence* (§4.3) that the rule's triggering condition no longer holds. Recorded as `incident.condition_cleared_at` + event `condition_cleared`. It does **not** change `lifecycle_state`.
- **Incident resolved:** `lifecycle_state=resolved`. By an operator (`/resolve`) or, for `run_stuck` only, by the system when the condition clears (§4.4).
- **Closed by operator:** `lifecycle_state=closed_no_action` (human only).
- **Reopened:** the *same* incident row returns to `reopened` after being terminal: by the detector (same `dedup_key` fires again) or an operator.
- **New episode:** a *different* `dedup_key`, hence a new row.
Missing data, connector failure, an aged-out run, or a `running`/`unknown` status is **never** affirmative evidence.

## 3. Schema (migrations; match `entities.json` exactly)
### 0004_incidents
- `incident`, `incident_event` columns as in `entities.json` (including `seq bigint GENERATED ALWAYS AS IDENTITY`, unique: the total order of events; same-transaction events share `occurred_at`, so the timeline orders and paginates by `seq`, not `(occurred_at,id)`). Enums via CHECK: `type` ∈ {run_failed, run_stuck, run_partial_streak, freshness_sla_breach, schema_drift, connector_unavailable}; `severity` ∈ {info, warning, critical}; `status` ∈ {open, acknowledged, resolved}; `lifecycle_state` ∈ the 11 values of `API_SPEC.md` §5 (Phase 3 uses detected, reopened, resolved, closed_no_action); `event_type` ∈ {detected, comment, acknowledged, unacknowledged, condition_cleared, condition_recurred, episode_extended, reopened, resolved, closed_no_action, investigation_started, hypothesis, action_taken}; `actor` matches `^(system|ai_agent|human:[0-9a-f-]{36})$`.
- Constraints: `UNIQUE (pipeline_id,type,dedup_key)`; `UNIQUE (id,is_simulated)`; composite FKs pinning `is_simulated` (both tables); `incident.dedup_key` non-empty; **status consistency CHECK**: `status = CASE WHEN lifecycle_state IN ('resolved','closed_no_action') THEN 'resolved' WHEN acknowledged_at IS NOT NULL THEN 'acknowledged' ELSE 'open' END`; `(resolved_at IS NOT NULL) = (status='resolved')`; `(acknowledged_at IS NULL) = (acknowledged_by IS NULL)`. FK `incident_event→incident` is `ON DELETE RESTRICT`.
- **Partial unique index** `ux_incident_one_open_episode ON incident (pipeline_id, type) WHERE type IN ('freshness_sla_breach','run_partial_streak','connector_unavailable') AND lifecycle_state NOT IN ('resolved','closed_no_action') AND condition_cleared_at IS NULL` — at most one open, uncleared incident per pipeline per episode type. `schema_drift` and run types are excluded on purpose (several concurrent shapes/runs are legitimate).
- **Triggers (DB-enforced, tested with raw SQL):**
  1. `incident_event` is append-only: BEFORE UPDATE OR DELETE raises. (TRUNCATE by the table owner is not blocked; test cleanup uses it. Documented limitation.)
  2. `incident` rows are never deleted (BEFORE DELETE raises) and `pipeline_id, type, dedup_key, is_simulated, detected_at, created_at` are immutable (BEFORE UPDATE raises on change).
  3. **Atomic state+audit:** a DEFERRABLE INITIALLY DEFERRED constraint trigger on `incident` (AFTER INSERT, and AFTER UPDATE when any of `lifecycle_state, status, acknowledged_at, condition_cleared_at, resolved_at` changed) requires `EXISTS (SELECT 1 FROM incident_event e WHERE e.incident_id = NEW.id AND e.tx_id = txid_current())`. `incident_event.tx_id bigint NOT NULL DEFAULT txid_current()`. A state change committed without an event in the same transaction fails at COMMIT.
- A `ck`/trigger rejecting `is_simulated=true` incidents from being produced by the detector is **not** needed (the detector only reads `is_simulated=false` pipelines); the composite FK already pins consistency.
### 0005_detection_config
- `pipeline.connector_unavailable_threshold int NOT NULL DEFAULT 3 CHECK (>=1)`; `partial_streak_threshold` already exists (default 3, add `CHECK (>=2)` if absent).
- `detection_rule_config(rule_type pk CHECK in the six types, severity CHECK in {info,warning,critical}, enabled bool default true, auto_resolve_on_clear bool default false, updated_at)` with **`CHECK (NOT auto_resolve_on_clear OR rule_type='run_stuck')`**. Seeded by the migration with the owner-approved defaults: run_failed/run_stuck/freshness_sla_breach/schema_drift/connector_unavailable → `critical` ("high"), run_partial_streak → `warning` ("medium"); `run_stuck.auto_resolve_on_clear=true`, all others false.
- `detection_setting(id smallint pk CHECK id=1, max_poll_age_seconds int default 5400, run_age_limit_seconds int default 86400, updated_at)` seeded with one row.
- Registry CLI additions (idempotent, no network): `registry set-thresholds --slug S [--partial-streak N] [--connector-failures N]`; `detection list`; `detection set-rule --type T [--severity V] [--enabled true|false] [--auto-resolve true|false]`; `detection set-setting --max-poll-age-seconds N | --run-age-limit-seconds N`. `registry seed` must not overwrite operator-changed thresholds. Detector code reads **no** thresholds/severities from constants.
- Migration tests: up/down/up, `downgrade 0003` leaves Phase 2 intact, models-vs-DB autogenerate diff is empty, drift check 0.

## 4. Detector (CPE) — deterministic, pure rules + thin I/O
Layout: `control_plane/detection/{config.py,facts.py,rules.py,runner.py}`. `rules.py` is pure: `evaluate(facts: PipelineFacts, cfg: DetectorConfig, now: datetime) -> Evaluation`. **No `datetime.now()` anywhere in `control_plane/`**; the clock is injected (`now` argument / `Clock` callable) so every debounce test is deterministic. Only `real, non-simulated` pipelines are evaluated.

### 4.1 Observation gate (evaluated first)
Let `T = pipeline.connector_unavailable_threshold`, `F = sync_state.consecutive_poll_failures`, `P = sync_state.last_successful_poll_at`.
- `F >= T` → gate `connector_unavailable`: emit only the `connector_unavailable` finding (key `uuid5(NS, pipeline_id||'connector_unavailable'||coalesce(P::text,'never'))`); **suspend every other rule and every clear/auto-resolve**; existing incidents are untouched (no event, no change).
- else `P is null` → gate `never_observed`: nothing fires, nothing clears.
- else `now - P > max_poll_age_seconds` → gate `stale_observation` (DataOps itself stopped polling): nothing fires, nothing clears. Counted as `suspended`, never reported as healthy.
- else gate `observable`: evaluate §4.2/§4.3.
Suspension returns "unknown", never "healthy": the detector never writes a health verdict, only incidents and clears.

### 4.2 Rules (observable gate; severity/enabled from `detection_rule_config`; disabled rules emit nothing)
Candidate runs are those with `started_at >= now - run_age_limit_seconds` (bounds first-sync backfill floods; late-arriving rows inside the bound are still caught because keys are per-run).
- **run_failed:** each candidate run with `normalized_status='failed'` → key `run.id::text`, `triggering_pipeline_run_id=run.id`.
- **run_stuck:** each candidate run with `normalized_status='stuck'` → key `run.id::text`.
- **run_partial_streak:** order the pipeline's runs by `(started_at DESC, external_id DESC NULLS LAST, id)`, **excluding only `running`** (in flight, no outcome yet). The streak is the maximal leading block consisting solely of `partial`. `succeeded`, `failed`, `unknown`, `stuck` all **end** the streak and are never counted as partial. Fires when `len(streak) >= pipeline.partial_streak_threshold` and the newest streak run is a candidate. Key `uuid5(NS, pipeline_id||'partial_streak'||first_run_id_of_streak)` where *first* = the earliest run of the block. (This narrows `DATA_MODEL.md` §5.2's "NOT IN succeeded" wording; ADR 0011.)
- **freshness_sla_breach:** `last_success` = latest run with `normalized_status='succeeded'`, `ref = coalesce(ended_at, started_at)`. Breach iff `now - ref > freshness_threshold_seconds`. Never succeeded: breach iff `now - pipeline.created_at > freshness_threshold_seconds` (key `...||'never'`). Key `uuid5(NS, pipeline_id||'freshness'||coalesce(ref::text,'never'))`.
- **schema_drift:** each candidate run with `normalized_status='unknown'` → key `uuid5(NS, pipeline_id||'schema_drift'||sha256('unrecognized status: '||raw_status))`; one finding per distinct raw status; `triggering_pipeline_run_id` = newest such run. (Column-signature drift is **not** implemented: Phase 2 does not collect one. Documented limitation.)
Findings carry `severity`, `summary` (short, sanitized, no upstream free text beyond `raw_status` capped at 80 chars), and `evidence` jsonb (observed values **and the thresholds used**, plus `first_run_id` for streaks).

### 4.3 Affirmative-evidence clears (observable gate only; otherwise never)
For each non-terminal incident of the pipeline with `condition_cleared_at IS NULL`:
- **run_stuck:** the triggering run's *current* `normalized_status` ∈ {succeeded, partial, failed} (a terminal known status written by a later sync cycle than detection; `running`, `unknown`, `stuck`, row missing = not cleared).
- **run_failed:** never cleared by the system (a finished run cannot un-fail; humans resolve).
- **run_partial_streak:** a `succeeded` run exists with `started_at` later than the streak's newest partial run. A later `failed`/`unknown`/`stuck` ends the streak but is **not** recovery.
- **freshness_sla_breach:** evaluation shows `now - ref <= freshness_threshold_seconds` for the pipeline's current last success.
- **connector_unavailable:** gate is observable (so `F < T`, `P` recent) **and** `F = 0`.
- **schema_drift:** never cleared by the system.
A cleared incident gets `condition_cleared_at = now` and event `condition_cleared` (once; idempotent). If the same key fires again while the incident is non-terminal and cleared → reset `condition_cleared_at=NULL` and event `condition_recurred`.

### 4.4 Narrow auto-resolution (owner decision, amends the Phase 0.1 "no system resolve" rule — ADR 0011)
Only when `detection_rule_config.auto_resolve_on_clear` is true (DB-restricted to `run_stuck`) and a `run_stuck` incident is *newly* cleared per §4.3 in this tick: in the **same transaction** set `lifecycle_state=resolved`, `status=resolved`, `resolved_at=now`; events `condition_cleared` then `resolved` with actor `system`, `detail={"resolution_method":"system_detected_recovery","resolution_reason":"<evidence>","automatic":true}`. The system never changes upstream state, restarts anything, or executes recovery. If the stuck run later shows `failed`, that is the stuck condition clearing **and** `run_failed` firing independently (separate key/incident). No other type auto-resolves, ever.

### 4.5 Applying findings (lifecycle module, `control_plane/incidents/lifecycle.py`)
One DB transaction per pipeline per tick. First statement: `SELECT ... FROM pipeline WHERE id=:p FOR UPDATE` (serializes detectors per pipeline; operator transitions lock only the incident row, so no lock-order cycle). For each finding:
1. `INSERT ... ON CONFLICT (pipeline_id,type,dedup_key) DO NOTHING RETURNING id`. Inserted → event `detected` (`to_state=detected`), done.
2. Conflict → `SELECT ... FOR UPDATE` the row: non-terminal → no-op (or `condition_recurred` if cleared); terminal (`resolved`/`closed_no_action`) → **reopen**: `lifecycle_state=reopened`, clear `resolved_at`, `acknowledged_*`, `condition_cleared_at`; event `reopened` (actor `system`, `detail={"reopened": true}`). (Phase 4 will add the automatic `reopened→investigating`; Phase 3 has no investigation, so `reopened` is a stored state.)
3. Episode types (freshness, partial streak, connector) with a **new** key while an open, uncleared incident of the same pipeline+type exists (the partial unique index would reject a second row): do not insert; update that incident's `evidence` and add event `episode_extended` (once per distinct new key, recorded in `evidence.known_keys`). Handles late-arriving metadata that shifts an episode boundary.
Ticks that change nothing write nothing (no events, no UPDATEs, no `updated` churn). Repeated ticks are idempotent; replays and late rows converge to the same set of incidents.

### 4.6 Job
`jobs/detection.py` → job `detect-incidents`, interval 30 min, registered in `jobs/registry.py`, run under the per-job advisory lock by `run_job` like the others; honors `COLLECTION_ENABLED=false` (no-op `skipped_disabled`). It never imports collectors. Detail dict: pipelines evaluated, per-gate counts (`suspended_connector`, `suspended_stale`, `suspended_never_observed`), `created`, `reopened`, `extended`, `cleared`, `auto_resolved`. A failure on one pipeline is isolated; others still run; job reports failed.

## 5. Operator transitions (CPE service; AFE exposes)
`control_plane/incidents/service.py`; each function takes `(session, incident_id, operator_id, now, ...)`, locks the incident row `FOR UPDATE`, validates, writes state + event in the caller's transaction (caller commits), and raises `IncidentNotFound` / `TransitionConflict(code)` / `ValidationFailed(code)`.
| Action | From | To / effect | Notes |
|---|---|---|---|
| acknowledge | detected, reopened (non-terminal) | sets `acknowledged_by/at`, `status=acknowledged` | already acknowledged → 409 `ALREADY_ACKNOWLEDGED` |
| unacknowledge | non-terminal, acknowledged | clears flag | not acknowledged → 409 |
| comment | any | event `comment`, `detail.text` ≤2000 chars | never changes state |
| resolve `system_detected_recovery` | detected, reopened | `resolved` | requires `condition_cleared_at` set else 409 `CONDITION_NOT_CLEARED` |
| resolve `manual_override` | detected, reopened | `resolved` | requires non-empty `resolution_reason` ≤1000 chars else 400 `RESOLUTION_REASON_REQUIRED`; labeled in event |
| resolve `automated_revalidation` | — | — | 409 `RESOLUTION_METHOD_UNAVAILABLE` (needs Phase 5 recovery) |
| close-no-action | detected, reopened | `closed_no_action` | optional `reason` in event |
| reopen | resolved, closed_no_action | `reopened`; clears resolved/ack/cleared | optional `reason`; reopening a non-terminal incident → 409 `INCIDENT_STATE_CONFLICT` |
Operator `manual_override` from `detected`/`reopened` extends `API_SPEC.md` §4.5 (which scopes it to recovery states) because Phase 3 has no recovery states; it stays human, labeled, reasoned and audited. **Concurrency:** all transitions serialize on the incident row lock; of two simultaneous reopens exactly one succeeds and the other gets 409 `INCIDENT_STATE_CONFLICT`; detector-vs-operator conflicts resolve the same way (second sees the new state; the detector then no-ops, an operator gets 409). Reopen of an incident whose condition is still active is re-reopened/no-op by the detector via the dedup rule — never a duplicate row.

## 6. API (AFE) — `/api/v1`, all require auth; reads `viewer`, writes `operator`
Implement exactly `endpoints.json`: `GET /incidents` (filters `pipeline_id`, `lifecycle_state`, `status`, `severity`, `type`, `open_only`; keyset cursor on `(detected_at DESC, id)`, `limit` 1–100 default 20; response `{items,next_cursor}` same `Page[T]` style as Phase 2), `GET /incidents/{id}`, `GET /incidents/{id}/timeline` (keyset on `seq`), `POST .../comments`, `.../acknowledge`, `.../unacknowledge`, `.../resolve`, `.../close-no-action`, `.../reopen`. Deferred (not built): `POST /incidents` manual creation.
- `IncidentOut`: `id, pipeline_id, pipeline_slug, type, severity, status, lifecycle_state, triggering_pipeline_run_id, summary, evidence, detected_at, resolved_at, acknowledged_by_id, acknowledged_at, condition_cleared_at, allowed_actions[]` (computed from state + role; informational, the server still enforces). `dedup_key` is **not** exposed. `EventOut`: `id, actor, event_type, from_state, to_state, detail, occurred_at`.
- Errors use the existing `{error:{code,message}}` envelope: 404 `INCIDENT_NOT_FOUND`; 409 `INCIDENT_STATE_CONFLICT|ALREADY_ACKNOWLEDGED|CONDITION_NOT_CLEARED|RESOLUTION_METHOD_UNAVAILABLE`; 400 `RESOLUTION_REASON_REQUIRED`; 403 role; 422 malformed UUID/body. Writes: one transaction, state + event atomic, return the updated `IncidentOut`.
- Phase 2 touch-ups owned by AFE: `GET /metrics/overview` items gain `open_incident_count` (non-terminal, real pipelines); `freshness_rules.compute_health` takes the debounce threshold from `pipeline.connector_unavailable_threshold` (drop the hard-coded 3); `/pipelines/{id}` exposes the new threshold fields read-only. Public-demo router untouched.
- Reads of `incident`/`incident_event` go through CPE's `repository/incidents.py`: `list_incidents(session, *, filters, cursor, limit)`, `get_incident(session, id)`, `list_events(session, incident_id, cursor, limit)`, `open_incident_counts(session) -> dict[UUID,int]`. CPE delivers these (CP1) before AFE needs a database.

## 7. Frontend (AFE) — minimal and functional
Nav link "Incidents"; `/incidents` (table: severity, type, pipeline, state, detected; filter open/all; load-more) and `/incidents/[id]` (summary, evidence key/values, condition-cleared notice with "resolve" suggestion, timeline, action buttons driven by `allowed_actions`: acknowledge/unacknowledge, comment, resolve (method select + reason), close, reopen). Overview shows open incident count per pipeline linking to the filtered list. Viewer role sees no write buttons. Reuse Phase 2 cold-start/`useApi`/`Protected`; a 409 shows the server message and refreshes the incident. vitest tests for list, detail actions, 409 handling, viewer read-only, cold-start. No AI, recovery or simulation UI.

## 8. Acceptance tests
CPE (real Postgres): pure-rule table tests with injected clock (each rule, gates, streak status participation incl. running/unknown/failed/stuck cases, thresholds and severities from config, disabled rules, never-succeeded freshness); migration up/down + drift; DB trigger tests via raw SQL (append-only, immutability, state-without-event fails at commit, partial unique index, status CHECK, auto_resolve CHECK); lifecycle tests (create, no-op replay, reopen vs new, extend on shifted boundary, clears, auto-resolve only `run_stuck`, stuck→failed independent run_failed); **connector failure/recovery** (suspension leaves existing incidents untouched, no clear/auto-resolve during suspension, `connector_unavailable` raised alone, cleared after recovery); **late metadata** (late failed run creates one incident; late success between partials does not clear; shifted streak start extends not duplicates); **repeated ticks** (N ticks = no new rows/events); **concurrency with real threads and with separate OS processes** (≥4 `detect-incidents` CLI processes and operator actions racing: one incident per key proven by the unique indexes, one `detected` event, conflicting reopens → exactly one winner, state/event consistency invariant holds after the storm); atomicity fault injection (failure between state and event rolls back both); import-boundary test additions only via lead (`tests/ci`).
AFE: router tests (auth 401/403, role gates, filters/pagination, every transition + error code, evidence/no-`dedup_key` leakage, timeline order) and frontend tests above.
Executed vs deferred is reported honestly; anything not run is *deferred*, never "passed".

## 9. Checkpoints
CP1 (CPE): migrations 0004/0005 + models + repository read functions + drift 0 → CPE messages the lead *and* AFE once. CP2 (CPE): pure rules + config + gates + unit tests. CP3 (CPE): lifecycle + job + CLI + integration/concurrency/multi-process. CP2' (AFE): schemas + routers + frontend against CP1 (routers may be built from the contract before CP3; transition endpoints are integration-tested once CPE's `service.py` lands, signature frozen in §5). CP4 (lead): independent acceptance, Compose smoke, browser check, docs, ADR, commit.

## 10. Hard prohibitions (carry-over)
No real upstream access, no credentials, no cloud/DNS/spend, no OpenAI, no RAG/investigation, no recovery execution, no simulation lab, no scheduling enablement, no keep-alive, never claim exactly-once (the guarantees are named DB constraints), do not touch the public-demo router.
