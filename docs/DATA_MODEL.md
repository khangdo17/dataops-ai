# Canonical Data Model

**Status: Authoritative (Phase 0.1 remediation).** This is the **single
source of truth** for every entity DataOps AI persists in its own
database. `SYSTEM_DESIGN.md`, `API_SPEC.md`, `AI_AGENT_DESIGN.md`, and
`SECURITY.md` must reference the entities/fields defined here rather than
redefine them; if any of those documents' illustrative JSON examples or
prose descriptions conflict with this document, **this document wins** and
the other document should be corrected to match (data-engineer is the
primary writer / final say on this file per the Phase 0.1 ownership
rules — see `docs/_team_tasklist.md`).

**Once Phase 1 code exists**, this authority is bounded by `SYSTEM_DESIGN.md`
§16: Alembic migrations become the executable source of truth for schema
*structure*, and this document becomes the rationale for *why* that
structure exists — kept in sync with the migrations, not the reverse.

This revision supersedes the Phase 0 version of this document. It resolves
three P0 items raised by an independent architecture review:

- **Item 1 (Canonical DB model)**: every entity group the platform needs
  across all six roadmap phases, phase-tagged so no phase migrates tables
  it does not yet use.
- **Item 2 (Incident idempotency)**: the Phase 0 unique constraint
  `(pipeline_id, type, triggering_pipeline_run_id)` is **broken** for any
  incident type with no triggering run, because SQL unique constraints
  treat `NULL != NULL` — two absence/freshness incidents for the same
  pipeline would both have `triggering_pipeline_run_id = NULL` and the
  constraint would silently permit both. §5 replaces it with a non-null
  `dedup_key` design.
- **Item 3 (Metadata sync correctness)**: the Phase 0 claim that "replaying
  an old cached response after a newer one... converges to the same
  state" (quoted from the superseded version of this document) is
  **incorrect as stated** — a plain `ON CONFLICT ... DO UPDATE` upsert is
  idempotent only against replaying an *identical* response twice; it does
  **not**, by itself, protect against an out-of-order replay regressing
  already-applied state. §6 names the actual mechanism (a monotonic
  per-pipeline sequence guard) that provides that protection, and gives
  each of the eight correctness concerns the review asked for its own
  concrete subsection. No "exactly-once" claim is made anywhere in this
  document; §6.0 states explicitly what guarantee is and is not provided.

It also includes the physical data-model half of **Item 4 (Simulation
isolation)** — the DB-enforced structural mechanism that keeps simulated
rows provably distinguishable from, and incapable of reaching, real
credentials or (future) real recovery execution. The execution-boundary
architecture around this physical model is data-architect's `SYSTEM_DESIGN.md`
(task #26); the security review of the combination is
qa-security-engineer's (task #27).

**Item 5 (connector health vs. pipeline health)** is addressed in this
revision (task #29), following data-architect's architecture
(`SYSTEM_DESIGN.md` §13, task #28): `sync_state.connector_health`/
`consecutive_poll_failures`/`last_successful_poll_at` (§3) and
`incident.type = 'connector_unavailable'` (§4, §5.2) are this document's
contribution to that item — see §11 for the precise boundary against the
pre-existing, narrower `normalized_status = 'unknown'` case.

This model lives entirely inside DataOps AI's own database. It is
DataOps AI's internal representation of facts pulled from two external,
independently-owned Supabase projects, **plus** state DataOps AI itself
generates (incidents, investigations, recovery actions, knowledge base).
It is **not** a schema migration applied to either pipeline's project.

## 0. Design goals (carried forward, extended)

1. Represent both pipelines' actual, verified run-metadata shapes
   (`air_quality_pipeline_runs` and the inferred `pipeline_runs`,
   `REPOSITORY_ANALYSIS.md`) without forcing one pipeline's richer shape
   onto the other.
2. Keep DataOps AI's own primary keys independent of the source systems'
   keys; dedup correctly whether or not the source exposes a stable
   `run_id` correlator.
3. Support polling-based incremental sync against two independent,
   unmodified Supabase projects with zero new runtime dependency on either
   pipeline (ADR 0002) — with the sync mechanism's actual correctness
   guarantees stated precisely, not asserted (§6).
4. Carry enough structure for incident detection, AI root-cause
   investigation, and human-gated recovery, with every incident
   deterministically deduplicatable regardless of whether it has a single
   triggering run (§5).
5. **New**: make simulated data structurally — not just conventionally —
   incapable of colliding with real data, real credentials, or a real
   recovery effect, at every layer this schema touches (§7).
6. **New**: introduce each entity group only in the phase that actually
   needs it (§1), so no phase's migration ships tables with no code path
   using them yet.

## 1. Entity → phase map

| Entity | Phase introduced | Why that phase |
|---|---|---|
| `operator_account`, `refresh_token` | **1 — Foundation** | Roadmap Phase 1 explicitly scopes "auth scaffolding (JWT issuance, roles, `recovery:execute` scope)"; nothing else in Phase 1 has business logic yet. |
| `pipeline`, `source`, `pipeline_connector_credential` | **2 — Metadata Integration** | Roadmap Phase 2 explicitly scopes "Pipeline Registry CRUD" — registry rows have no consumer before Collectors exist. |
| `pipeline_run`, `pipeline_run_source_result`, `sync_state` | **2 — Metadata Integration** | Collectors/Normalizer/reconciliation are Phase 2's own deliverable. |
| `incident`, `incident_event` | **3 — Data Quality & Incident Management** | Detector + Incident Lifecycle are Phase 3's deliverable; nothing can populate these tables before then. |
| `investigation`, `knowledge_base_document`, `knowledge_base_chunk`, `incident_resolution_summary`, `eval_case` | **4 — AI Investigation & Evaluation** | The Intelligence Plane (evidence assembly, RAG corpora, structured output storage, eval harness) is Phase 4's deliverable. |
| `recovery_action`, `recovery_audit_event`, `simulation_run` | **5 — Failure Simulation & Controlled Recovery** | The Recovery Orchestrator and Failure Simulation Lab are Phase 5's deliverable. |
| *(none — Phase 6 adds no new entities)* | **6 — Testing/Benchmarking/Deployment** | Phase 6 measures against entities that already exist; it does not introduce new ones. |

**Simulation-isolation columns are the one deliberate exception to
"introduce only when needed."** `is_simulated` (plus its enforcing
composite foreign key, §7.2) is added to `pipeline` from its Phase 2
inception, and to `pipeline_run`/`incident`/`investigation`/
`recovery_action`/`recovery_audit_event` from each of *their* respective
phase-of-introduction, rather than retrofitted onto live tables by a
later Phase 5 migration. Rationale: this is a single boolean plus one
composite-key relationship — cheap to carry from a table's first
migration — versus a security-sensitive constraint retrofitted onto a
table that may already hold real foreign-key fan-out by the time Phase 5
starts. This is the opposite failure mode from "unnecessary future
tables": no *table* is created before it is needed, but a *column* whose
retrofit cost is high and whose add-now cost is near-zero is added at
first use. Every phase before Phase 5 will only ever observe
`is_simulated = false` in practice; the column and its constraint simply
exist and are inert until Phase 5's Failure Simulation Lab ships.

## 2. Phase 1 — Auth entities

### `operator_account`
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `email` | text, unique, not null | |
| `password_hash` | text, not null | argon2, per `API_SPEC.md` §2 |
| `role` | text enum (`viewer`\|`operator`\|`admin`), not null | `API_SPEC.md` §2 |
| `recovery_execute_scope` | boolean, not null, default `false` | Modeled as a distinct grantable flag, not folded into `role`, exactly so a future maker-checker policy (different person required for approve vs. execute, `API_SPEC.md` §9 open question) is "don't grant this flag to a second admin," not a schema change. |
| `is_active` | boolean, not null, default `true` | Deactivation without deletion, preserves `incident_event.actor`/audit FK history. |
| `created_at`, `updated_at` | timestamptz | |

### `refresh_token`
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `operator_account_id` | FK → `operator_account` | |
| `token_hash` | text, unique, not null | Raw token value is never stored, only a hash of it (same discipline as credential handling, `SECURITY.md` §2). |
| `issued_at`, `expires_at` | timestamptz | 7-day expiry, `API_SPEC.md` §2. |
| `revoked_at` | timestamptz, nullable | Set on logout or detected reuse. |
| `rotated_from_id` | FK → `refresh_token`, nullable, self-referential | Builds an auditable rotation chain (`API_SPEC.md` §2: "rotated on use"). |
| `created_from_ip` | text, nullable | |

**Indexes**: `operator_account(email)` unique; `refresh_token(operator_account_id)`;
`refresh_token(token_hash)` unique.

**Deliberately not modeled**: a generic server-side `session` table. The
MVP auth design (`API_SPEC.md` §2) is stateless JWT access tokens plus a
single server-tracked refresh artifact — `refresh_token` *is* the session
store; a separate session table would duplicate it for no behavior this
design needs yet.

## 3. Phase 2 — Pipeline registry & metadata sync

### `pipeline`
One row per upstream pipeline (2 real today: `air_quality`,
`market_pulse`; plus synthetic `is_simulated=true` rows created by the
Phase 5 Failure Simulation Lab, §7).

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `slug` | text, unique, not null | `air_quality` \| `market_pulse` \| `sim_<scenario>_<uuid>` for simulated rows |
| `display_name` | text | |
| `repo_url` | text, nullable | Null for simulated pipelines (no real repo backs them). |
| `supabase_project_ref` | text, nullable | Null for simulated pipelines. |
| `run_metadata_table` | text, nullable | `air_quality_pipeline_runs` \| `pipeline_runs`; null for simulated pipelines. |
| `declared_schedule` | text | Human-readable, e.g. `cron: 7 * * * *`. |
| `declared_schedule_interval_seconds` | int, not null | `3600` / `900`; used for freshness detection (§5.2) and poll cadence. |
| `job_timeout_seconds` | int, not null | `900` / `300`; used for `stuck` classification. |
| `has_run_id_correlator` | boolean, not null | `true` for air_quality, `false` for market_pulse — drives §6 dedup-key strategy. |
| `partial_streak_threshold` | int, not null, default `3` | Consecutive non-`succeeded` runs before a `run_partial_streak` incident fires (§5.2). |
| `is_simulated` | boolean, not null, default `false` | Structural isolation flag, §7. |
| `created_at`, `updated_at` | timestamptz | |

**Constraints**:
- `UNIQUE (id, is_simulated)` — exists *specifically* so child tables can
  FK against `(pipeline_id, is_simulated)` as a composite pair (§7.2);
  this is what makes simulation isolation DB-enforced rather than
  conventional.
- `CHECK (is_simulated = false OR slug LIKE 'sim_%')` — a simulated
  pipeline's slug is structurally distinguishable at a glance, as a second,
  independent (belt-and-suspenders) signal alongside the boolean.
- `CHECK (is_simulated = true OR (repo_url IS NOT NULL AND
  supabase_project_ref IS NOT NULL AND run_metadata_table IS NOT NULL))`
  — a *real* pipeline row cannot exist without the fields that identify
  what real system it observes; a simulated row cannot accidentally be
  mistaken for a connector-backed one.

> **Phase 2 implementation addition (ADR 0009):** `pipeline.freshness_threshold_seconds integer not null` (provisional defaults: `market_pulse` 4500, `air_quality` 7200). Migrations are authoritative; see `docs/schema/entities.json`.

### `source`
Unchanged from the Phase 0 design: one row per named upstream data
source/leg within a pipeline (`google_aq`, `open_meteo_cams`, `crypto`,
`exchange`, `vnindex`).

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `pipeline_id` | FK → `pipeline` | |
| `key` | text | |
| `display_name` | text | |
| `is_optional` | boolean | e.g. Google AQ is disabled by default. |

**Indexes**: `UNIQUE (pipeline_id, key)`.

### `pipeline_connector_credential`
New in this revision — gives `API_SPEC.md` §4.2's `GET/PUT
/pipelines/{id}/connector` endpoints a concrete backing table, and is the
second half of simulation isolation's "cannot reach real credentials"
guarantee (§7.3).

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `pipeline_id` | FK (composite, see below) | |
| `pipeline_is_simulated` | boolean, not null | Denormalized from `pipeline.is_simulated`, stamped by trigger (§7.1); exists purely to carry the composite FK. |
| `secret_reference` | text, not null | A key **name** in the external secret manager — never a secret value, per `SECURITY.md` §2. |
| `credential_kind` | text enum (`supabase_anon_key`\|`supabase_scoped_read_role`) | |
| `rotated_at` | timestamptz, nullable | |
| `created_at`, `updated_at` | timestamptz | |

**Constraints**:
- `UNIQUE (pipeline_id)` — one active credential row per pipeline for
  MVP; rotation updates in place (`rotated_at` records when), rotation
  *history* is an explicit non-goal for MVP.
- `FOREIGN KEY (pipeline_id, pipeline_is_simulated) REFERENCES
  pipeline(id, is_simulated)` **and** `CHECK (pipeline_is_simulated =
  false)` — together these make it structurally impossible to attach a
  credential reference to a simulated pipeline: the FK can only resolve
  against a `pipeline` row whose actual `is_simulated` value matches what
  is stamped here, and the `CHECK` then refuses anything but `false`. A
  write that tried to force `pipeline_is_simulated = false` against a
  pipeline that is actually `is_simulated = true` fails the FK lookup
  (no such `(id, false)` tuple exists in `pipeline` for that id); a write
  that honestly stamped `true` fails the `CHECK`. There is no value of
  this row that both passes validation and points at a simulated pipeline.
  This pattern (composite FK carrying the parent's isolation flag + a
  `CHECK` pinning the required value) is reused verbatim by every other
  table in §7.2 and is specified once here rather than re-derived per
  table.

### `pipeline_run`
DataOps AI's own canonical run record. All Phase 0 fields are retained;
additions below close Item 3's correctness gaps (full detail in §6).

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `pipeline_id` | FK (composite, see §7.2) | |
| `is_simulated` | boolean, not null | Denormalized/stamped, composite-FK-enforced (§7.2). |
| `external_run_key` | text, not null | `run_id` (air_quality) \| `id::text` (market_pulse). |
| `external_id` | bigint, nullable | Source table's own `id`; used for keyset pagination (§6.3). Nullable only for synthetic simulated runs, which have no upstream row. |
| `started_at` | timestamptz, not null | |
| `ended_at` | timestamptz, nullable | Air Quality: observed. Market Pulse: derived `run_at + duration_ms` (ADR 0010); NULL when unknown. |
| `duration_ms` | int, nullable | |
| `raw_status` | text, not null | Verbatim source value. |
| `normalized_status` | text enum (`running`\|`succeeded`\|`partial`\|`failed`\|`stuck`\|`unknown`) | `unknown` is new in this revision — §6.7. |
| `rows_processed` | int, nullable | |
| `rows_failed` | int, nullable | |
| `error_summary` | text, nullable | |
| `raw_error_detail` | jsonb, nullable | |
| `source_payload` | jsonb, not null | Full raw row as pulled; forward-compatibility per ADR 0002. |
| `content_hash` | text, not null | **Redefined in §6.5** to cover this row's own mutable fields *and* a rollup of its `pipeline_run_source_result` children — the Phase 0 definition covered only the parent row. |
| `last_applied_cycle_seq` | bigint, not null, default `0` | **New.** The stale-update guard (§6.1) — a per-pipeline monotonic counter stamped by the collector cycle that most recently updated this row. |
| `synced_at` | timestamptz, not null | |
| `created_at` | timestamptz, not null | |

**Constraints**:
- `UNIQUE (pipeline_id, external_run_key)`.
- `FOREIGN KEY (pipeline_id, is_simulated) REFERENCES pipeline(id,
  is_simulated)`.

**Indexes**:
- `(pipeline_id, started_at DESC)` — recent-run queries, `API_SPEC.md`
  §4.3.
- `(pipeline_id, external_id)` — keyset pagination cursor (§6.3).
- Partial index on `(pipeline_id) WHERE normalized_status IN ('running',
  'stuck')` — fast open-run-watch-list scan without reading
  `sync_state`'s jsonb array at all (an alternative/complement to the
  jsonb watch list — see §6.2 note).

### `pipeline_run_source_result`
Unchanged shape from Phase 0, with the same mutable-field-hashing
addition as `pipeline_run`.

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `pipeline_run_id` | FK → `pipeline_run` | |
| `source_id` | FK → `source` | |
| `status` | text, not null | Includes `unknown` as a valid value (§6.7). |
| `api_calls` | int, nullable | |
| `rows_written` | int, nullable | |
| `error_message` | text, nullable | |
| `content_hash` | text, not null | **New.** Hash of this row's own mutable fields (`status`, `api_calls`, `rows_written`, `error_message`); rolled up into the parent's `content_hash` (§6.5). |

**Indexes**: `UNIQUE (pipeline_run_id, source_id)`; `(source_id)`.

### `sync_state`
| Column | Type | Notes |
|---|---|---|
| `pipeline_id` | FK → `pipeline`, PK | |
| `last_seen_external_id` | bigint, nullable | Keyset cursor (§6.3). |
| `next_cycle_seq` | bigint, not null, default `1` | **New.** Monotonic counter; incremented once per collector cycle, *before* the upstream HTTP call, and the captured value is what gets stamped onto every row the cycle upserts (§6.1). |
| `open_run_watch_list` | jsonb, not null, default `[]` | Unchanged — array of `external_run_key`s still open (`running`/`stuck`), re-polled every cycle until terminal or max watch age. |
| `last_poll_at` | timestamptz, nullable | |
| `last_poll_status` | text enum (`ok`\|`error`) | |
| `last_poll_error` | text, nullable | |
| `last_reconciliation_at` | timestamptz, nullable | |
| `collector_lock_held_until` | timestamptz, nullable | **New.** Belt-and-suspenders against the advisory-lock mechanism in §6.4 — if the process holding the Postgres advisory lock crashes without releasing it, the advisory lock itself is still released automatically by Postgres when that session ends, so this column is informational/diagnostic only (surfaced on a health-check endpoint), not a second locking mechanism. |
| `connector_health` | text enum (`ok`\|`error`), not null, default `ok` | **New (Item 5, task #29 — fulfills the requirement `SYSTEM_DESIGN.md` §13.2 sent to this document).** Set by the collector after every poll **attempt**, independent of what the poll's *content* says: a transport/auth-layer failure (timeout, connection error, 401/403, unparseable response) sets `error`; any completed request/response cycle sets `ok`, even if the response body itself reports a failed pipeline run — that is a pipeline signal (§5.2/§6.7), not a connector signal, and the two must never be conflated (`SYSTEM_DESIGN.md` §13.1's three-way state table). |
| `consecutive_poll_failures` | int, not null, default `0` | **New (Item 5, task #29).** Incremented on each `error` poll, reset to `0` on the next `ok` poll. Gates the Detector's `connector_unavailable` precondition (`SYSTEM_DESIGN.md` §13.3) so a single transient blip does not suspend freshness evaluation or raise an incident — only a sustained run of failures does. |
| `last_successful_poll_at` | timestamptz, nullable | **New (Item 5, task #29).** Last time `connector_health` was set to `ok`; used to measure how long a pipeline has been unobservable and to decide when the post-recovery reconciliation pass (`SYSTEM_DESIGN.md` §13.3) should run immediately rather than waiting for its normal schedule. |

## 4. Phase 3 — Incident lifecycle

### `incident`
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `pipeline_id` | FK (composite, see §7.2) | |
| `is_simulated` | boolean, not null | Denormalized/stamped, composite-FK-enforced. |
| `triggering_pipeline_run_id` | FK → `pipeline_run`, **nullable** | Semantic field: "which run to show/link in the UI, if any." **No longer the dedup key** — see `dedup_key` below and §5. |
| `type` | text enum (`run_failed`\|`run_stuck`\|`run_partial_streak`\|`freshness_sla_breach`\|`schema_drift`\|`connector_unavailable`) | `connector_unavailable` is **new (Item 5, task #29)** — raised instead of (never alongside) a freshness/absence/failure incident when the Detector's connector-health precondition (`SYSTEM_DESIGN.md` §13.3) finds `sync_state.connector_health = 'error'` past its threshold; its meaning is "DataOps AI cannot currently observe this pipeline," never "the pipeline is broken." |
| `dedup_key` | text, **not null** | **New, replaces the Phase 0 reliance on `triggering_pipeline_run_id` as the uniqueness key.** Computation rule is type-specific and fully specified in §5; never null for any type. |
| `severity` | text enum (`info`\|`warning`\|`critical`) | |
| `status` | text enum (`open`\|`acknowledged`\|`resolved`) | Coarse status, derived from `lifecycle_state` per `API_SPEC.md` §5's mapping table — kept as a real column (not a view) for simple filtering, recomputed by the same transaction that changes `lifecycle_state`. |
| `lifecycle_state` | text enum, 11 values (`API_SPEC.md` §5) | Authoritative fine-grained state; `API_SPEC.md` §5 owns the full transition table, this document owns the column's existence and its relationship to `dedup_key`/reopening (§5.3). |
| `acknowledged_by`, `acknowledged_at` | FK → `operator_account` / timestamptz, nullable | Non-blocking triage flag, `SYSTEM_DESIGN.md` §6. |
| `detected_at` | timestamptz, not null | |
| `resolved_at` | timestamptz, nullable | |
| `summary` | text | |
| `ai_root_cause` | jsonb, nullable | **Deprecated in favor of the `investigation` table (§ Phase 4).** Retained as a denormalized convenience copy of the *latest* investigation's `root_cause` object (written by the same transaction that completes an investigation), so a dashboard can render an incident list without a join — but `investigation` rows are the source of truth; this column is a read-optimization, never written independently of an `investigation` row. |
| `created_at` | timestamptz, not null | |

**Constraints**:
- `UNIQUE (pipeline_id, type, dedup_key)` — the corrected idempotency
  constraint. Always enforceable because `dedup_key` is never null
  (§5).
- `FOREIGN KEY (pipeline_id, is_simulated) REFERENCES pipeline(id,
  is_simulated)`.
- `UNIQUE (id, is_simulated)` — **new**, exists solely so `incident_event`
  (below) can carry the same composite-FK isolation pattern (§7.2) off
  `incident` directly, since an `incident_event` row has no `pipeline_id`
  column of its own to key off `pipeline` instead.

**Indexes**: `(pipeline_id, detected_at DESC)`; partial index on
`(pipeline_id, type) WHERE lifecycle_state NOT IN ('resolved',
'closed_no_action')` for "currently open incidents" queries.

### `incident_event`
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `incident_id` | FK (composite, see below) | |
| `is_simulated` | boolean, not null | **New (closes a gap `SYSTEM_DESIGN.md` §12.3 named explicitly: `incident_event` was the one row type in the reviewer's list the Phase 0.1 draft of this document had not yet propagated `is_simulated` to).** Denormalized/stamped from the parent `incident`, composite-FK-enforced below — identical mechanism to every other table in §7.2, applied here off `incident` rather than off `pipeline` directly. |
| `actor` | text (`system`\|`ai_agent`\|`human:<id>`) | |
| `event_type` | text (`detected`\|`investigation_started`\|`hypothesis`\|`action_taken`\|`comment`\|`resolved`) | |
| `detail` | jsonb | **Convention added for Item 7 (task #33, per backend-engineer's manual-bypass audit labeling, `API_SPEC.md` §4.7/§6):** on the `resolved` event, `detail` carries `{"resolution_method": "automated_revalidation" \| "manual_override" \| "system_detected_recovery", "resolution_reason": "<text>"}` (third value added in Phase 0.1 review follow-up, `API_SPEC.md` §4.5's connector/auto-healing resolution path — still always a human-clicked `/resolve` call per `SYSTEM_DESIGN.md` §6/§13.3, never zero-click), with `resolution_reason` mandatory when `resolution_method = "manual_override"` (enforced at the application layer that writes this row, not a DB `CHECK` on a jsonb field — kept a convention rather than a schema constraint for the same reason the other compound jsonb payloads in this document are, §8's `investigation` rationale). This is what makes a manual bypass of `/validate` labeled and auditable rather than indistinguishable from an automated pass, closing the acceptance criterion's "manual-bypass path is labeled, audited, and reconciled with the mandatory-human-approval claim." |
| `occurred_at` | timestamptz | |

**Constraints**: `FOREIGN KEY (incident_id, is_simulated) REFERENCES
incident(id, is_simulated)`.

**Indexes**: `(incident_id, occurred_at)`.

## 5. Incident idempotency: non-null dedup key design (Item 2)

### 5.1 The Phase 0 bug, precisely

The superseded constraint was `UNIQUE (pipeline_id, type,
triggering_pipeline_run_id)`. For `freshness_sla_breach` — an incident
type with no triggering run by definition — every row has
`triggering_pipeline_run_id = NULL`. Postgres (and standard SQL) unique
indexes treat each `NULL` as distinct from every other `NULL`, so this
constraint **does not prevent** two, or an unbounded number of, duplicate
`freshness_sla_breach` incidents for the same pipeline. The same defect
applies to any future incident type with no single triggering run.

### 5.2 `dedup_key` computation, per type family

Exactly one column, `incident.dedup_key text not null`, replaces the
broken constraint. It is computed **once, at incident-creation time**, by
the Deterministic Detector, and is immutable thereafter. Two families:

**Run-triggered types** (`run_failed`, `run_stuck`): a specific
`pipeline_run` row exists and already has a globally-unique id.

```
dedup_key = triggering_pipeline_run_id::text
```

Non-null by construction (the type cannot fire without a triggering run).
Since a given `pipeline_run` row is immutable once terminal and a new
occurrence of the same failure mode is always a *different* run, this
key is naturally fresh per occurrence — see §5.3 for why this means these
two types structurally never need the "reopen" path.

**Episode-based types** (`freshness_sla_breach`, `schema_drift`,
`run_partial_streak`): no single triggering run; the "occurrence" is an
*episode* bounded by two other facts the Detector can read directly from
`pipeline_run` history. The key is a **deterministic, name-based UUID**
(`uuid5`, i.e. a hash of a namespace + a name string into UUID shape —
not a randomly generated UUID) computed purely as a function of facts
already in the database, so the *same* ongoing episode always recomputes
the *same* key, and a genuinely *new* episode always computes a
*different* one, with no additional mutable "episode tracking" state
needed anywhere (keeping the Detector the stateless, side-effect-free
rule evaluator `SYSTEM_DESIGN.md` §3/§11.1 specifies):

| Type | `dedup_key` formula | Episode boundary, in words |
|---|---|---|
| `freshness_sla_breach` | `uuid5(NS, pipeline_id \|\| 'freshness' \|\| coalesce(last_successful_run_ended_at::text, 'never'))` | The episode is bounded by "the last time this pipeline actually succeeded" (or `'never'`, for a pipeline that has never once succeeded). Every detection tick during an ongoing breach reads the *same* `last_successful_run_ended_at` (nothing newer has succeeded), so it recomputes the *same* key. The moment a new run succeeds, the next detection tick's `last_successful_run_ended_at` changes, so the *next* breach (if any) computes a materially different key. |
| `schema_drift` | `uuid5(NS, pipeline_id \|\| 'schema_drift' \|\| detected_shape_hash)` | `detected_shape_hash` is a hash of the specific unexpected/missing column signature (or unrecognized status value, §6.7) the Normalizer observed. The same drift shape recomputes the same key on every subsequent poll (no duplicate spam for a persisting drift); a genuinely different drift shape gets its own key. |
| `run_partial_streak` | `uuid5(NS, pipeline_id \|\| 'partial_streak' \|\| first_run_id_of_streak)` | `first_run_id_of_streak` is the earliest `pipeline_run.id` such that every run from it through the most recent has `normalized_status NOT IN ('succeeded')`, and the count meets `pipeline.partial_streak_threshold`. Computed via a window-function read over `pipeline_run`, illustratively: `SELECT MIN(id) FROM (SELECT id, normalized_status, SUM(CASE WHEN normalized_status='succeeded' THEN 1 ELSE 0 END) OVER (ORDER BY started_at DESC) AS success_groups FROM pipeline_run WHERE pipeline_id = :pid ORDER BY started_at DESC) t WHERE success_groups = 0` — the earliest row in the unbroken non-success run ending at "now." A success breaking the streak changes this value for any *future* streak, so a resolved streak and a later new streak get different keys. |
| `connector_unavailable` | `uuid5(NS, pipeline_id \|\| 'connector_unavailable' \|\| coalesce(last_successful_poll_at::text, 'never'))` | **New (Item 5, task #29).** Same construction as `freshness_sla_breach`, substituting `sync_state.last_successful_poll_at` for "last success" — the episode is bounded by the last time the connector itself (not the pipeline) was last known reachable. Deliberately a *different* boundary fact from `freshness_sla_breach`'s, since the two types must never fire for the same underlying event (`SYSTEM_DESIGN.md` §13.3: the Detector suspends freshness/absence/failure evaluation entirely while connector health is `error`, so at most one of these two types can be open for a given pipeline at a time in practice — but they still need independently non-colliding keys, since nothing in the schema itself prevents evaluating both). |

`NS` is a fixed, documented namespace UUID constant for this project (any
valid RFC 4122 namespace works; the specific value is an implementation
detail, not an architecture decision). None of the three formulas above
depends on wall-clock "now" directly — only on stored facts — so they are
reproducible and testable without time-mocking.

### 5.3 Reopen vs. new: one uniform rule, not a per-type special case

Because `dedup_key` is designed so that "same key" means "same episode"
(not merely "same poll tick"), the reopen-vs-new decision falls out of a
single rule applied uniformly by the Incident Lifecycle module at
incident-creation time, with no type-specific branching in the rule
itself:

1. Compute `dedup_key` for the firing rule (per §5.2).
2. `SELECT ... FROM incident WHERE pipeline_id = :p AND type = :t AND
   dedup_key = :k FOR UPDATE` (row lock prevents a concurrent detection
   pass from racing this same decision).
3. **No row found** → `INSERT` a new `incident` in `lifecycle_state =
   detected`.
4. **Row found, `lifecycle_state` is non-terminal** (anything except
   `resolved`/`closed_no_action`) → no-op. This is the duplicate
   suppression Item 2's bug was supposed to provide and didn't for
   null-keyed types.
5. **Row found, `lifecycle_state` is terminal** (`resolved`\|
   `closed_no_action`) → `UPDATE ... SET lifecycle_state = 'reopened'`
   (which `API_SPEC.md` §5's transition table immediately advances to
   `investigating`), append an `incident_event(event_type='detected',
   detail={"reopened": true})`. This is the **only** case that means
   "recompute landed on an already-closed row" — which, given the
   episode-boundary design, means the underlying condition was closed
   (by a human, or an auto-resolve) while the actual episode boundary
   (last success / drift shape / streak start) had not actually moved.
   That is precisely a recurrence of the *same* unresolved problem, not
   a new one, so reopening (preserving the original incident's history/
   thread) is more correct than fragmenting it into a second row.

For **run-triggered types**, step 5 is reachable only if the exact same
`triggering_pipeline_run_id` fired the same `type` twice — impossible by
construction, since a `pipeline_run` row is immutable once it reaches a
terminal `normalized_status` and cannot itself "become stuck again."
These two types therefore always land on step 3 (brand-new key every
occurrence) in practice; this is a consequence of the key design, not a
separate rule carved out for them.

This closes the acceptance criterion precisely: a non-null key exists for
every type (§5.2), and the reopen-vs-new decision is one concrete,
code-expressible rule (§5.3 steps 2–5), not a hand-wavy heuristic.

## 6. Metadata sync correctness (Item 3)

### 6.0 What is actually guaranteed (read this before any subsection below)

**No exactly-once claim is made anywhere in this design**, and the
superseded Phase 0 wording — "replaying the same poll response twice, or
replaying an old cached response after a newer one, converges to the same
state" — is **withdrawn as incorrect**. What `ON CONFLICT ... DO UPDATE`
upsert alone guarantees is narrower than that sentence claimed: replaying
an **identical** response is a true no-op (idempotent in the strict
sense). It does **not**, on its own, protect against an **out-of-order**
replay — e.g., a retried HTTP request whose original attempt actually
reached the database and committed, racing a second, newer poll response
that commits first; if the stale retried response is then applied *after*
the newer one, a naive upsert would overwrite newer data with older data,
because upsert has no notion of "newer" or "older," only "the values I
was just given." §6.1 names the actual mechanism — a monotonic
per-pipeline sequence guard — that prevents that regression. **What is
actually guaranteed, end to end, is: at-least-once delivery from the
poll+reconciliation combination (§6.8), with idempotent-and-monotonic
application (§6.1+upsert together) such that the stored state converges
to the latest-known value regardless of delivery order, within a bounded
staleness window (§6.8).** This is "eventually consistent, order-safe
upsert," not "exactly-once processing" — no component in this design
can guarantee a given upstream change is observed and applied exactly
one time; it can guarantee it is never applied *out of order* and is
never silently lost beyond the stated staleness bound.

### 6.1 Stale-update protection

Mechanism: a **monotonic, per-pipeline, collector-cycle sequence number**,
not a wall-clock timestamp (wall clocks can skew; a counter cannot).

- `sync_state.next_cycle_seq` is read and incremented (`UPDATE sync_state
  SET next_cycle_seq = next_cycle_seq + 1 WHERE pipeline_id = :p
  RETURNING next_cycle_seq - 1`) **once, at the start of a collector
  cycle, before the upstream HTTP call is made.** The captured value
  (call it `seq`) is stamped onto every `pipeline_run`/
  `pipeline_run_source_result` row this cycle's response produces.
- The upsert that applies a row's new values is **guarded**, not a plain
  `ON CONFLICT DO UPDATE`:
  ```sql
  INSERT INTO pipeline_run (..., last_applied_cycle_seq) VALUES (..., :seq)
  ON CONFLICT (pipeline_id, external_run_key) DO UPDATE SET
    raw_status = EXCLUDED.raw_status,
    ended_at = EXCLUDED.ended_at,
    ...,
    last_applied_cycle_seq = EXCLUDED.last_applied_cycle_seq
  WHERE pipeline_run.last_applied_cycle_seq < EXCLUDED.last_applied_cycle_seq;
  ```
  If a stale (lower-`seq`) response is applied after a fresher one already
  landed, the `WHERE` clause makes the `UPDATE` affect zero rows —
  correctly a no-op, rather than a silent regression.
- This directly fixes the withdrawn claim in §6.0: upsert's
  `ON CONFLICT` handles *duplicate* delivery; this guard handles
  *out-of-order* delivery; the two mechanisms are complementary, and
  the sentence corrected in §6.0 conflated them.

### 6.2 Transactional checkpoint advancement

A single collector cycle's **upserts and its cursor advancement commit
in one database transaction**:

```
BEGIN;
  -- upsert every pipeline_run / pipeline_run_source_result row
  -- fetched this cycle (guarded per §6.1)
  UPDATE sync_state
    SET last_seen_external_id = :max_external_id_this_batch,
        last_poll_at = now(), last_poll_status = 'ok'
    WHERE pipeline_id = :p;
COMMIT;
```

If the process crashes between the first upsert and `COMMIT`, Postgres's
own atomicity means **nothing in this transaction is visible** — the next
poll cycle re-reads the identical upstream window (the cursor never
advanced) and re-applies it, which is safe because §6.1's guard makes
every individual row-upsert in that re-applied batch either a no-op
(already-current rows, same `seq` tried again — actually a *new* cycle
gets a *new*, higher `seq`, so this is a fresh application with a fresh
sequence number, not a replay of the old `seq` — still safe, since the
values themselves are re-read from the authoritative upstream source, not
from a cache) or a correct update. There is **no partial-commit state** to
reason about beyond "did this transaction commit or not" — that is what
"transactional checkpoint advancement" means here, concretely, not an
assumption.

### 6.3 Keyset pagination

Already keyset (not offset) in the Phase 0 design; made explicit and
bounded in this revision:

```sql
SELECT * FROM air_quality_pipeline_runs
WHERE id > :last_seen_external_id
ORDER BY id ASC
LIMIT :page_size;  -- e.g. 500
```

- Loop: fetch a page, upsert it (§6.1/§6.2), advance
  `last_seen_external_id` to the page's max `id`, repeat **until** a page
  returns fewer than `page_size` rows (no more backlog) **or**
  `max_pages_per_poll` (a configured cap, e.g. 20) is reached for this
  single invocation.
- If the cap is hit with backlog still remaining (realistic after
  extended DataOps AI downtime), the cursor still only advances to
  wherever this cycle actually got — **never an optimistic jump past
  unseen rows** — and the remaining backlog is simply picked up by the
  *next* scheduled cycle. This bounds worst-case single-poll duration
  without ever skipping a row.

### 6.4 Concurrent collector locking

Per `SYSTEM_DESIGN.md` §5.7, a single in-process scheduler is the MVP
design, so only one instance of a given pipeline's collector *should* run
at a time — but a slow cycle overlapping its own next scheduled trigger,
or a future horizontally-scaled deployment, could violate that
assumption. Mitigation, purely at the database level (no new
infrastructure):

```sql
SELECT pg_try_advisory_lock(hashtext(:pipeline_id::text));
-- if false: another cycle holds the lock for this pipeline; skip this
-- cycle entirely (log it), do not queue or retry immediately — the next
-- scheduled trigger will try again.
-- if true: proceed with the cycle; release in a finally/ensure block:
SELECT pg_advisory_unlock(hashtext(:pipeline_id::text));
```

Advisory locks are session-scoped: if the holding process crashes without
calling `pg_advisory_unlock`, Postgres releases the lock automatically
when that session ends — there is no stuck-lock failure mode requiring a
manual clear. `sync_state.collector_lock_held_until` (§3) is purely
diagnostic (surfaced on a health endpoint so "is a cycle currently
running" is human-observable), not a second enforcement mechanism —
the advisory lock is the actual enforcement.

### 6.5 Complete mutable-field hashing

The Phase 0 `content_hash` covered only `pipeline_run`'s own mutable
columns and **omitted its children's** (`pipeline_run_source_result`'s
`status`/`api_calls`/`rows_written`/`error_message`) — meaning a change
to a single per-source result, with the parent row's own columns
unchanged, would not have been detected by the Phase 0 reconciliation
pass's hash comparison. Corrected definition:

```
own_hash            = sha256(canonical_json({raw_status, ended_at,
                        duration_ms, rows_processed, rows_failed,
                        error_summary, raw_error_detail}))
source_result_hash_i = sha256(canonical_json({status, api_calls,
                        rows_written, error_message}))     -- per child row
source_results_hash = sha256(concat(sort_by(source_id,
                        [source_result_hash_i for each child])))
pipeline_run.content_hash = sha256(own_hash || source_results_hash)
```

`canonical_json` means: object keys sorted recursively, arrays left in
their natural (already-stable, source-determined) order — necessary so
semantically-identical JSON with different key ordering does not falsely
register as "changed." `pipeline_run_source_result.content_hash` (§3) is
the per-child `source_result_hash_i` above, stored so the reconciliation
pass (§6.8) can diff at the child-row level without recomputing the
parent's rollup every time.

### 6.6 Per-source result reconciliation

`pipeline_run_source_result` rows are **derived** by the Normalizer from
the parent raw payload — they are not independently fetched from a
separate upstream table (Air Quality's per-source detail is columns on
one row, not child rows; Market Pulse's `sources` jsonb is likewise one
field on one row). "Per-source reconciliation" therefore means: every
time a parent `pipeline_run` is re-synced (new poll or reconciliation
pass), the Normalizer re-derives the full set of `pipeline_run_source_result`
rows from the re-fetched raw payload and upserts each one keyed on
`(pipeline_run_id, source_id)`, guarded by the same §6.1 sequence check
applied at the child-row level (child rows carry no separate `seq` column
of their own — they inherit guarding from being upserted in the same
transaction as their parent, under the parent's `seq`). Because these
children have no independent upstream existence, there is no
"disappeared upstream" case to handle for them — only "changed" (new
`content_hash`) or "unchanged" (no-op).

### 6.7 Unknown and unsupported source statuses

`normalized_status` (on `pipeline_run`) and `status` (on
`pipeline_run_source_result`) both include an explicit `unknown` value,
new in this revision. Mapping rule: if a raw status string does not match
any entry in the Normalizer's known mapping table for that pipeline (e.g.
upstream introduces a new status value DataOps AI has never seen), the
Normalizer maps it to `unknown` — **never** to `failed` (which would
raise a false incident) and **never** to `succeeded` (which would mask a
real problem). An `unknown` mapping additionally computes a
`schema_drift` `dedup_key` using `detected_shape_hash = hash("unrecognized
status: " || raw_value)` (§5.2's `schema_drift` row, reused rather than
inventing a new incident type for this specific case — the taxonomy
already distinguishes drift episodes by their `detected_shape_hash`, and
an unrecognized status value is just one more drift shape). This keeps
the Normalizer's behavior on an unexpected input a named, tested case
rather than an unhandled exception that could crash the collector loop
(`SYSTEM_DESIGN.md` §7's fault-isolation table already requires this
defensive posture; this is its concrete mapping-table expression).

### 6.8 Late source updates and bounded reconciliation guarantees

Two timescales, stated as explicit bounds, not open-ended promises:

- **Recent rows** (within one poll interval): caught by the next
  scheduled poll cycle, bounded by that pipeline's configured poll
  interval (§ADR 0002: ~5 min for Market Pulse, ~10–15 min for Air
  Quality).
- **Rows missed by every poll cycle since** (DataOps AI downtime, a
  transient collector failure spanning multiple cycles, clock skew
  causing an out-of-order delivery the watch list's max-age heuristic
  already force-finalized): caught by the **daily full reconciliation
  pass**, which re-reads a trailing window (`N` days, configured ≥ the
  open-run watch list's max watch age with margin, e.g. `N = 7`) and
  re-diffs every row's recomputed `content_hash` (§6.5, now covering
  children too) against the stored value, upserting any mismatch under
  the same §6.1 guard (the reconciliation pass is itself just another
  "cycle" and draws its own `seq` from `sync_state.next_cycle_seq`).

**The stated guarantee, precisely**: any upstream change that occurred
before the most recent reconciliation pass, to a row still within the
reconciliation window and still present upstream (not deleted/rotated —
neither pipeline is verified to retain these specific tables indefinitely,
`REPOSITORY_ANALYSIS.md` §1), will be reflected in DataOps AI's store
within one reconciliation cycle (≤ 24h) of that change, **or sooner** if
a poll cycle happens to catch it first. This is **not** a guarantee that
every change is caught the instant it happens, and it is **not** a
guarantee at all for a row that falls out of the reconciliation window
or is removed upstream before reconciliation runs — those are explicit,
named limits of the design, not silently assumed away.

## 7. Simulation isolation (Item 4 physical model)

### 7.1 The flag and how it propagates

`pipeline.is_simulated` (§3) is the single source of truth. Every other
table that needs to know whether its own rows are simulated carries a
**denormalized, trigger-stamped copy** of that same value — never an
independently-settable flag an application bug could desynchronize from
the parent:

```sql
CREATE OR REPLACE FUNCTION stamp_is_simulated() RETURNS trigger AS $$
BEGIN
  SELECT is_simulated INTO NEW.is_simulated
  FROM pipeline WHERE id = NEW.pipeline_id;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
-- attached BEFORE INSERT OR UPDATE OF pipeline_id on every table below
```

Tables carrying this stamped `is_simulated` column, and what they key off:
`pipeline_connector_credential` (as `pipeline_is_simulated`, keyed off
`pipeline`, §3), `pipeline_run` (keyed off `pipeline`), `incident` (keyed
off `pipeline`), `incident_event` (keyed off **`incident`**, not
`pipeline` directly — it has no `pipeline_id` column of its own, §4),
`investigation` (keyed off `pipeline`, §8), `recovery_action` (keyed off
`pipeline`, §9), `recovery_audit_event` (keyed off `pipeline`, §9). This
is the complete list the reviewer's acceptance criterion named — "pipeline
metadata, incidents, investigations, recovery actions, metrics" — with
`incident_event` added as the one row type an earlier draft of this
document had missed (`SYSTEM_DESIGN.md` §12.3 flagged it explicitly).
**"Metrics" is deliberately not its own row type here**: this schema has
no stored aggregate/metrics table (`API_SPEC.md` §4.3's `/metrics/overview`
and `/pipelines/{id}/metrics` are live queries computed from `pipeline_run`
and `incident`, not materialized tables) — any such query can already
filter `WHERE is_simulated = false` at the source because every row it
aggregates over already carries an FK-enforced flag; there is nothing
further to propagate to.

### 7.2 The enforcement pattern (stated once, applied to every table above)

For every table `T` in the list above (reading `incident` in place of
`pipeline` for `incident_event`'s own FK, per the note above):

```sql
ALTER TABLE T ADD CONSTRAINT T_pipeline_is_simulated_fk
  FOREIGN KEY (pipeline_id, is_simulated)
  REFERENCES pipeline (id, is_simulated);
```

This is **not** merely "the trigger copies a value" (which an application
bug or a direct `UPDATE` bypassing the trigger could still desynchronize)
— it is a referential-integrity constraint: Postgres will not permit a
row in `T` whose `(pipeline_id, is_simulated)` pair does not exist as an
actual `(id, is_simulated)` tuple in `pipeline`. If `pipeline`'s row for
that id is `is_simulated = true`, the *only* tuple that exists for that
id is `(id, true)`; a `T` row claiming `(id, false)` has no matching
parent tuple and the insert/update is rejected outright. This is what
makes the acceptance criterion's "DB/service-enforced, not just
conventional" literal: the database itself refuses the inconsistent row;
no application code path needs to be trusted to have checked correctly
first (though the trigger in §7.1 is still there so correct application
code doesn't have to compute the value itself).

`pipeline_connector_credential`'s additional `CHECK
(pipeline_is_simulated = false)` (§3) is the same pattern specialized to
"this table may only reference non-simulated pipelines at all" — the
strongest form of the constraint, used specifically for the credential
table because it is the one table where "simulated path reaches a real
credential" would be the actual security failure the review's acceptance
criterion names.

### 7.3 "Cannot reach real credentials," concretely

A simulated pipeline (`pipeline.is_simulated = true`) can, by §7.2's
`CHECK`, **never** have a row in `pipeline_connector_credential` at all —
there is no code path (correct or buggy) that can create one, because the
database rejects it unconditionally. Since `pipeline_connector_credential`
is the *only* table that stores a `secret_reference`, and the Collectors
(`data_plane/collectors`) resolve credentials exclusively through that
table, a simulated pipeline's Collector lookup (if one were ever
mistakenly invoked, which it should not be — Collectors only poll
`is_simulated = false` pipelines by registry construction) would find no
row and fail closed, not silently use a wrong or real credential.

### 7.4 "Cannot reach real recovery execution," concretely

`recovery_action.executor` (§8) is a **not-null column, stamped at insert
time by a trigger**, computed as:

```
executor = CASE WHEN is_simulated THEN 'mock_action'
                ELSE map_action_type_to_executor(action_type) END
```

The execution code in `control_plane/recovery/actions/` is specified
(design contract, binding on whoever implements it) to **dispatch solely
on `recovery_action.executor`** — never by re-deriving "is this
simulated" from a separately-fetched `pipeline.is_simulated` value at
call time. This closes the gap between "the database says this row is
simulated" and "the code that executes it re-checks a value that could,
in principle, be fetched from a stale cache or a different query path
than the one that stamped `executor`." Combined with §7.2's FK making
`is_simulated` itself unforgeable independent of the real parent
`pipeline` row, this is the full chain: a simulated incident's recovery
action is *stamped* `mock_action` at creation (unforgeable, since
`is_simulated` itself is FK-enforced), and the executor *only* ever reads
that stamp, never a second, independently-computed signal that could
drift from it.

### 7.5 `simulation_run` and cleanup

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `scenario_key` | text (`stuck_run`\|`partial_failure_streak`\|`schema_drift`\|`freshness_sla_breach`) | `API_SPEC.md` §4.8. |
| `pipeline_id` | FK (composite, see below) | The synthetic `is_simulated=true` pipeline row created or reused for this run. |
| `pipeline_is_simulated` | boolean, not null | Denormalized from `pipeline.is_simulated`, stamped by trigger (§7.1); exists purely to carry the composite FK, same pattern as `pipeline_connector_credential` (§3). |
| `status` | text (`running`\|`completed`\|`cleaned_up`) | |
| `started_by` | FK → `operator_account` | |
| `started_at` | timestamptz | |
| `resulting_incident_id` | FK → `incident`, nullable | |
| `cleaned_up_at` | timestamptz, nullable | |

**Constraint** (added in Phase 0.1 security review, #27): `FOREIGN KEY
(pipeline_id, pipeline_is_simulated) REFERENCES pipeline(id,
is_simulated)` **and** `CHECK (pipeline_is_simulated = true)` — the same
pinned-value composite-FK pattern as `pipeline_connector_credential` (§3),
specialized to the opposite pin. Before this constraint, `pipeline_id`
was a plain FK with no DB-enforced guarantee that the referenced pipeline
was actually simulated; the cleanup-safety argument below relied entirely
on the application-layer invariant that `POST /simulation/runs`
(`API_SPEC.md` §4.8) always creates/reuses a synthetic pipeline — a real
bug in that one endpoint could have pointed `simulation_run.pipeline_id`
at a real pipeline with no database-level objection. The pin closes that
gap the same way §7.2 closes it for every other simulation-adjacent
table.

`DELETE /simulation/runs/{id}` (`API_SPEC.md` §4.8) deletes every row
across `pipeline_run`/`incident`/`investigation`/`recovery_action`/
`recovery_audit_event` where `pipeline_id` matches this run's synthetic
pipeline — a trivially safe query (`WHERE pipeline_id = :pid`) precisely
*because* every one of those tables' rows for that `pipeline_id` is
guaranteed `is_simulated = true` by §7.2's FK, **and now `simulation_run`
itself is held to the same guarantee** rather than trusting the
application layer to have pointed it at a synthetic pipeline in the first
place.

## 8. Phase 4 — Investigation records & knowledge base

### `investigation`
New in this revision as a **first-class table** — Phase 0 only sketched
`incident.ai_root_cause` as a jsonb blob. `API_SPEC.md` §4.6 already
treats "an investigation" as its own addressable resource
(`investigation_id`, independently pollable status) — it deserves its own
row, with `incident.ai_root_cause` demoted to a denormalized convenience
copy of the latest one (§4).

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | `investigation_id` in `API_SPEC.md`/`AI_AGENT_DESIGN.md`. |
| `incident_id` | FK → `incident` | |
| `pipeline_id`, `is_simulated` | FK (composite, §7.2) | Denormalized from `incident` for filtering/isolation. |
| `trigger` | text (`automatic`\|`manual`) | `AI_AGENT_DESIGN.md` §1.1/§8. |
| `status` | text (`pending`\|`running`\|`completed`\|`failed`) | |
| `started_at`, `completed_at` | timestamptz, nullable | |
| `model` | text | Provider/model id, versioned (`AI_AGENT_DESIGN.md` §6.1). |
| `prompt_version` | text | |
| `hypothesis` | text, nullable | `root_cause.hypothesis`. |
| `confidence` | numeric(3,2), nullable | `root_cause.confidence`, 0–1 float. Promoted to a real column (not left inside jsonb) specifically because it is filtered/aggregated on for the false-confidence-rate metric (`AI_AGENT_DESIGN.md` §7.1). |
| `uncertainty_flag` | boolean, not null, default `false` | Promoted to a real column for the same reason. |
| `uncertainty_reason` | text, nullable | |
| `verified_facts` | jsonb, not null, default `[]` | Array of `{statement, evidence_ids}`. |
| `alternative_hypotheses` | jsonb, not null, default `[]` | |
| `similar_past_incidents` | jsonb, not null, default `[]` | |
| `evidence` | jsonb, not null, default `[]` | Wire-level `{type, ref}` array (`API_SPEC.md` §4.6). |
| `recommended_actions` | jsonb, not null, default `[]` | `{action_type, rationale, confidence, target, supporting_evidence_ids}[]`. |
| `reasoning_trace` | jsonb, not null, default `[]` | |
| `citations` | jsonb, not null, default `[]` | Array of internal `E*` symbolic IDs. |
| `citation_validation` | jsonb, nullable | `{passed, unsupported_claims, retry_count}`. |
| `error` | text, nullable | |
| `created_at` | timestamptz, not null | |

**Why the compound sub-structures stay jsonb rather than normalized
tables**: `verified_facts`/`alternative_hypotheses`/`evidence`/
`recommended_actions`/`reasoning_trace`/`citation_validation` are
schema-validated at the application layer against `AI_AGENT_DESIGN.md`
§3's JSON Schema, which is still explicitly evolving there ("additive,
non-breaking fields") — normalizing them into tables now would mean a
migration every time that schema gains a field, for structures that are
never queried/filtered element-by-element (only read whole, for display,
or validated whole, by code). The scalar fields that genuinely are
filtered/aggregated on (`status`, `confidence`, `uncertainty_flag`,
`model`, `trigger`) are promoted to real typed columns for exactly that
reason — this is a deliberate, stated normalization boundary, not an
oversight.

**Constraints**: partial unique index `(incident_id) WHERE trigger =
'automatic'` — makes "at most one automatic investigation per incident"
(`AI_AGENT_DESIGN.md` §1.1/`API_SPEC.md` §4.6, corrected in Phase 0.1 from
an earlier "exactly-once" phrasing to at-least-once-triggering made safe
by this very constraint) a structural DB guarantee, not merely a
convention the Incident Lifecycle module is trusted to honor — a retried
or duplicate trigger attempt hits this index and no-ops rather than
creating a second row; it is this uniqueness constraint, not a scheduler
guarantee, that is actually exactly-once here. `FOREIGN
KEY (pipeline_id, is_simulated) REFERENCES pipeline(id, is_simulated)`.

**Indexes**: `(incident_id, created_at)`.

### `knowledge_base_document` (RAG Corpus A)
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `source_type` | text (`pipeline_readme`\|`pipeline_doc`\|`dataops_internal_doc`\|`runbook`\|`known_limitations`) | `AI_AGENT_DESIGN.md` §2.1. |
| `pipeline_id` | FK → `pipeline`, nullable | Null for cross-pipeline/general docs. |
| `source_path` | text | File path or doc identifier. |
| `title` | text | |
| `content_hash` | text | Detects doc changes needing re-chunk/re-embed. |
| `last_refreshed_at` | timestamptz | |
| `created_at` | timestamptz | |

**Indexes**: `(pipeline_id)`.

### `knowledge_base_chunk`
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `document_id` | FK → `knowledge_base_document` | |
| `chunk_index` | int | Ordering within document. |
| `heading_breadcrumb` | text | |
| `chunk_text` | text | |
| `token_count` | int | |
| `embedding` | `vector(N)` (pgvector) | `N` = embedding model's dimensionality, configured, not hardcoded. |
| `embedding_model` | text | Versioned. |
| `created_at` | timestamptz | |

**Indexes**: `(document_id)`; pgvector HNSW or IVFFlat index on
`embedding`, per `SYSTEM_DESIGN.md` §5.5; `(pipeline_id)` via a join to
`knowledge_base_document` (denormalizing `pipeline_id` directly onto the
chunk is an acceptable later optimization if retrieval-path profiling
calls for it — not adopted now, no measured need yet).

### `incident_resolution_summary` (RAG Corpus B, and eval-set seed)
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `incident_id` | FK → `incident`, unique | One row per *resolved* incident. |
| `pipeline_id` | FK → `pipeline` | Denormalized for filtered retrieval. |
| `incident_type` | text | Denormalized. |
| `symptom_summary` | text | **Sanitization boundary** (Item 6, qa-security-engineer's `SECURITY.md` tasks #31/#32): this is the named field their sanitization/allowlisting step operates on before embedding — authored/reviewed to exclude operator PII per `AI_AGENT_DESIGN.md` §2.4/`SECURITY.md` §6, which this document does not re-litigate, only names the hook. |
| `confirmed_root_cause` | text | Same sanitization boundary as above. |
| `resolution_action` | text | |
| `outcome` | text | |
| `embedding` | `vector(N)` | |
| `embedding_model` | text | |
| `created_at` | timestamptz | |

**Indexes**: pgvector index on `embedding`; `(pipeline_id, incident_type)`.

### `eval_case`
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `source` | text (`simulation`\|`hand_authored`\|`production_graduated`) | `AI_AGENT_DESIGN.md` §7.2. |
| `pipeline_id` | FK → `pipeline`, nullable | |
| `incident_resolution_summary_id` | FK → `incident_resolution_summary`, nullable | Set only for `production_graduated` — the eval set and Corpus B grow from the same underlying fact, per `AI_AGENT_DESIGN.md` §7.2, by this shared reference rather than a copy. |
| `scenario_description` | text | |
| `expected_hypothesis_summary` | text | |
| `expected_incident_type` | text | |
| `created_at` | timestamptz | |

**Indexes**: `(pipeline_id)`.

## 9. Phase 5 — Recovery actions & audit

### `recovery_action`
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `incident_id` | FK → `incident` | |
| `pipeline_id`, `is_simulated` | FK (composite, §7.2) | Denormalized from `incident`. |
| `action_type` | text enum (`advisory_retry`\|`force_finalize_stuck_run`\|`acknowledge_and_monitor`) | `API_SPEC.md` §4.7/§6; extensible for a documented Phase 2+ real-executor addition. |
| `executor` | text, **not null**, trigger-stamped | `'mock_action'` for simulated rows, else `map_action_type_to_executor(action_type)` — §7.4. Execution code dispatches on this column only. |
| `status` | text (`proposed`\|`approved`\|`rejected`\|`executing`\|`validated`\|`failed`) | |
| `proposed_by` | text (`ai_agent`\|`human:<id>`) | |
| `source_investigation_id` | FK → `investigation`, nullable | |
| `target_run_id` | FK → `pipeline_run`, nullable | May be null (`AI_AGENT_DESIGN.md` §3 example: `{"pipeline_id": "market_pulse", "run_id": null}`). |
| `affected_source_keys` | text[], not null, default `'{}'` | **New (Item 7, task #33 — field backend-engineer requested for their corrected `/validate` design, `API_SPEC.md` §4.7/§6).** Computed server-side at propose time from `target_run_id`'s `pipeline_run_source_result` rows whose status was unhealthy, then **frozen (immutable after propose)** — this is what lets `/validate` check whether the *specific originally-broken source* recovered, rather than the run's aggregate status (which could wrongly validate a recovery when the originally-broken source is still down but masked by a different source being healthy, or wrongly fail one when an unrelated source broke afterward — the exact defect the review's acceptance criterion #7 named). Empty array for incidents with no `triggering_pipeline_run_id` (freshness/absence, schema-drift, connector-unavailable). Maps to the `target.affected_source_keys` field in `API_SPEC.md`'s wire representation — `target` itself is not a separate stored jsonb column here, since `{pipeline_id, run_id}` is already available from this row's own `pipeline_id`/`target_run_id` columns; the API layer assembles the wire-level `target` object from these normalized columns rather than duplicating them in a parallel jsonb blob. |
| `params` | jsonb | |
| `deep_link`, `copyable_command` | text, nullable | `API_SPEC.md` §4.7/§6. |
| `rationale` | text | |
| `confidence` | numeric(3,2), nullable | Only populated when AI-proposed. |
| `proposed_at` | timestamptz | |
| `approved_at`, `approved_by` | timestamptz / FK, nullable | |
| `rejected_at`, `rejected_by`, `rejection_reason` | nullable | |
| `executed_at`, `executed_by` | timestamptz / FK, nullable | |
| `execution_attestation` | text, nullable | Human attestation text for `advisory_retry`, `API_SPEC.md` §6. |
| `validated_at` | timestamptz, nullable | |
| `validation_result` | text enum (`pending`\|`original_source_recovered`\|`original_source_still_failing`\|`no_subsequent_run_observed`\|`freshness_recovered`\|`still_stale`\|`not_applicable`), nullable | **Retyped from a generic jsonb to this explicit enum (Item 7, task #33, per backend-engineer's `/validate` algorithm, `API_SPEC.md` §4.7/§6).** Written by `/validate`, which checks `affected_source_keys` (above) against the specific source(s) that were actually broken, not the run's aggregate `normalized_status`. |
| `created_at` | timestamptz | |

**Constraints**: `FOREIGN KEY (pipeline_id, is_simulated) REFERENCES
pipeline(id, is_simulated)`.

**Indexes**: `(incident_id)`; `(status)`; `(pipeline_id, created_at)`.

### `recovery_audit_event`
| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `recovery_action_id` | FK → `recovery_action` | |
| `pipeline_id`, `is_simulated` | FK (composite, §7.2) | Denormalized, so dashboards/metrics can filter real-vs-simulated audit history without a join — the acceptance criterion's "...across pipeline metadata, incidents, investigations, recovery actions, **metrics**" clause. |
| `from_status`, `to_status` | text | |
| `actor` | text (`system`\|`human:<id>`) | |
| `occurred_at` | timestamptz | |
| `detail` | jsonb | |

**Indexes**: `(recovery_action_id, occurred_at)`.

Append-only — no `UPDATE`/`DELETE` path in application code (enforced by
convention + a `REVOKE UPDATE, DELETE` grant on this table from the
application's DB role, so it is enforced at the database permission
level, not merely by application discipline).

## 10. ERD

Split into two diagrams for readability — the `pipeline_id`/`incident_id`
columns shown in both are the same columns, joining the two halves.

```mermaid
erDiagram
    PIPELINE ||--o{ SOURCE : has
    PIPELINE ||--o| PIPELINE_CONNECTOR_CREDENTIAL : "has (non-simulated only)"
    PIPELINE ||--o{ PIPELINE_RUN : produces
    PIPELINE ||--|| SYNC_STATE : "tracked by"
    PIPELINE_RUN ||--o{ PIPELINE_RUN_SOURCE_RESULT : contains
    SOURCE ||--o{ PIPELINE_RUN_SOURCE_RESULT : "result for"
    OPERATOR_ACCOUNT ||--o{ REFRESH_TOKEN : holds

    PIPELINE {
        uuid id PK
        text slug
        boolean is_simulated
        int declared_schedule_interval_seconds
        int job_timeout_seconds
        int partial_streak_threshold
        boolean has_run_id_correlator
    }
    SOURCE {
        uuid id PK
        uuid pipeline_id FK
        text key
        boolean is_optional
    }
    PIPELINE_CONNECTOR_CREDENTIAL {
        uuid id PK
        uuid pipeline_id FK
        boolean pipeline_is_simulated
        text secret_reference
        text credential_kind
    }
    PIPELINE_RUN {
        uuid id PK
        uuid pipeline_id FK
        boolean is_simulated
        text external_run_key
        text normalized_status
        text content_hash
        bigint last_applied_cycle_seq
    }
    PIPELINE_RUN_SOURCE_RESULT {
        uuid id PK
        uuid pipeline_run_id FK
        uuid source_id FK
        text status
        text content_hash
    }
    SYNC_STATE {
        uuid pipeline_id PK
        bigint last_seen_external_id
        bigint next_cycle_seq
        jsonb open_run_watch_list
        text connector_health
        int consecutive_poll_failures
        timestamptz last_successful_poll_at
    }
    OPERATOR_ACCOUNT {
        uuid id PK
        text email
        text role
        boolean recovery_execute_scope
    }
    REFRESH_TOKEN {
        uuid id PK
        uuid operator_account_id FK
        text token_hash
    }
```

```mermaid
erDiagram
    PIPELINE ||--o{ INCIDENT : "raised for"
    PIPELINE_RUN ||--o{ INCIDENT : "may trigger"
    INCIDENT ||--o{ INCIDENT_EVENT : "has timeline"
    INCIDENT ||--o{ INVESTIGATION : "has (1 automatic + N manual)"
    INCIDENT ||--o{ RECOVERY_ACTION : "has proposals"
    INVESTIGATION ||--o{ RECOVERY_ACTION : "may source"
    RECOVERY_ACTION ||--o{ RECOVERY_AUDIT_EVENT : "has audit trail"
    INCIDENT ||--o| INCIDENT_RESOLUTION_SUMMARY : "summarized by (once resolved)"
    INCIDENT_RESOLUTION_SUMMARY ||--o| EVAL_CASE : "may graduate into"
    KNOWLEDGE_BASE_DOCUMENT ||--o{ KNOWLEDGE_BASE_CHUNK : "chunked into"
    PIPELINE ||--o{ SIMULATION_RUN : "backs (is_simulated pipelines)"
    SIMULATION_RUN ||--o| INCIDENT : "produces"

    INCIDENT {
        uuid id PK
        uuid pipeline_id FK
        boolean is_simulated
        uuid triggering_pipeline_run_id FK
        text type
        text dedup_key
        text lifecycle_state
        text status
    }
    INCIDENT_EVENT {
        uuid id PK
        uuid incident_id FK
        boolean is_simulated
        text actor
        text event_type
    }
    INVESTIGATION {
        uuid id PK
        uuid incident_id FK
        boolean is_simulated
        text trigger
        text status
        numeric confidence
        boolean uncertainty_flag
    }
    RECOVERY_ACTION {
        uuid id PK
        uuid incident_id FK
        boolean is_simulated
        text action_type
        text executor
        text status
        text_array affected_source_keys
        text validation_result
    }
    RECOVERY_AUDIT_EVENT {
        uuid id PK
        uuid recovery_action_id FK
        boolean is_simulated
        text actor
    }
    INCIDENT_RESOLUTION_SUMMARY {
        uuid id PK
        uuid incident_id FK
        text symptom_summary
        text confirmed_root_cause
    }
    EVAL_CASE {
        uuid id PK
        text source
        uuid incident_resolution_summary_id FK
    }
    KNOWLEDGE_BASE_DOCUMENT {
        uuid id PK
        text source_type
        uuid pipeline_id FK
    }
    KNOWLEDGE_BASE_CHUNK {
        uuid id PK
        uuid document_id FK
    }
    SIMULATION_RUN {
        uuid id PK
        uuid pipeline_id FK
        text scenario_key
        text status
        uuid resulting_incident_id FK
    }
```

## 11. Explicit non-goals / deferred items

- **Connector health vs. pipeline health (Item 5) — now resolved** (task
  #29, following data-architect's architecture in `SYSTEM_DESIGN.md` §13,
  task #28). `sync_state.connector_health`/`consecutive_poll_failures`/
  `last_successful_poll_at` (§3) and `incident.type = 'connector_unavailable'`
  (§4, §5.2) are the fields this document contributes. `pipeline_run`'s
  `unknown` `normalized_status` (§6.7) remains a narrower, different case
  ("the Normalizer didn't recognize a value it *did* receive") and must
  not be conflated with "the collector couldn't reach the source at all,"
  which is what `connector_health = 'error'` means.
- DataOps AI does not sync or store either pipeline's actual *data*
  tables (`crypto_prices`, `air_quality_hourly`, etc.) — only
  run-metadata, unchanged from Phase 0.
- Rotation *history* for `pipeline_connector_credential` (only
  "currently active + last rotated at" is modeled) — no evidence yet that
  a full rotation audit trail is needed at this scale; easy to add later
  (an additive table) if it becomes one.
- A generic `session` table beyond `refresh_token` — see §2.

## References

- `docs/REPOSITORY_ANALYSIS.md` — verified upstream schemas, scheduling,
  retry behavior.
- `docs/adr/0002-metadata-integration.md` — why pull-based polling, not
  push; this document's §6 is the corrected, detailed mechanism behind
  that ADR's decision (see the ADR's own amendment note).
- `docs/SYSTEM_DESIGN.md` — three-plane architecture, module boundaries,
  Detector/Lifecycle responsibility split this document's §5 depends on.
- `docs/API_SPEC.md` — incident `lifecycle_state` transition table (§5),
  recovery execution boundaries (§6), investigation wire contract (§4.6)
  this document's `investigation`/`recovery_action` tables back.
- `docs/AI_AGENT_DESIGN.md` — structured-output schema (§3), RAG corpora
  design (§2) this document's `investigation`/`knowledge_base_*`/
  `incident_resolution_summary` tables back.
- `docs/SECURITY.md` — credential handling (§2), data retention/PII (§6)
  this document's `pipeline_connector_credential` and
  `incident_resolution_summary` sanitization-boundary notes defer to.

> **Phase 3 implementation additions (ADR 0011; migrations authoritative, see `docs/schema/entities.json`):** `incident.condition_cleared_at`, `incident.evidence jsonb`, `incident_event.{from_state,to_state,tx_id,seq}`, extended `event_type` set, `pipeline.connector_unavailable_threshold`, tables `detection_rule_config` and `detection_setting`, partial unique index `ux_incident_one_open_episode`, append-only / same-transaction-event / immutability triggers. `ai_root_cause` is not created until Phase 4. §5.2's partial-streak definition is narrowed to consecutive `partial` runs only; severities `high`/`medium` are stored as `critical`/`warning`.

> **Phase 4 implementation additions (ADR 0012; migrations 0006/0007 and `docs/schema/entities.json` are authoritative):** `confidence` is stored as `confidence_level` (`low|medium|high`, heuristic) plus `uncertainty_reason`, not a numeric column; `investigation.trigger` is CHECKed to `manual`; one active row per incident and one completed row per `cache_key` **for `hypotheses`/`insufficient_evidence` outcomes only** (partial unique indexes); a DB trigger rejects hypothesis results whose citations are absent or not in the stored evidence; `incident_resolution_summary.origin` (`real|synthetic`) is CHECKed against `incident_id`; `llm_usage` (append-only ledger, forward-only status), `llm_model_price`, `llm_setting` (budgets default 0). `incident.ai_root_cause` was not created.

> **Phase 4.1 addition (migration 0008):** `eval_run` (name unique; `status` planned/running/paused/completed/stopped/failed; `plan_hash`, `config`, caps, `resume_after`, lease columns, `result`) and `eval_run_item` (unique `(run_id, item_key)`; status pending/sending/done/failed/uncertain/skipped; `usage_id` -> `llm_usage`; `done` requires a result; a trigger makes done items immutable and forbids deletes). They hold evaluation bookkeeping only and never reference incidents or investigations.
