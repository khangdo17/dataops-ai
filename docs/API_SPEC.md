# API Specification (Phase 0)

Status: Proposed. Depends on `docs/REPOSITORY_ANALYSIS.md` and
`docs/DATA_MODEL.md` (data-engineer, both **done**) and on
data-architect's `docs/SYSTEM_DESIGN.md` + `docs/adr/0001-architecture.md`
(both **done** by the time this document was finalized — their
three-plane module layout, the "MVP recovery is advisory-only, zero
additional write credential" decision, and "AI investigation auto-triggers
on incident detection" decision are treated below as **authoritative and
already incorporated**, not as open disagreements; see §10 for exactly
what was reconciled and what was separately flagged back to
data-architect for sign-off). This document is the detailed design for
the FastAPI backend's REST contracts, incident lifecycle state machine,
auth/authz model, and recovery execution boundaries, built inside the
module layout `SYSTEM_DESIGN.md` already fixed. **Once Phase 1 code
exists**, per `SYSTEM_DESIGN.md` §16, the Pydantic/FastAPI models and the
generated OpenAPI schema become the executable source of truth for the
runtime contract, and this document becomes the rationale for *why* that
contract exists — kept in sync with the code, not the reverse. It does not contain code —
Phase 0 is planning only.

---

## 1. Architecture summary — modular monolith, three planes

Single deployable FastAPI service (+ separate Next.js frontend), organized
as a modular monolith with the three-plane layout and one-directional
import rule (`intelligence_plane → control_plane → data_plane`) fixed by
`SYSTEM_DESIGN.md` §2–§4. This document adopts that directory structure
verbatim and places every endpoint/concern from the task brief into it —
it does not introduce a parallel module tree.

```
dataops_ai/
  data_plane/
    collectors/
      base.py                    # shared Connector protocol: list_new_runs(), get_run(), health()
      air_quality.py              # read-only Supabase client, air_quality_pipeline_runs
      market_pulse.py             # read-only Supabase client, pipeline_runs
    normalize/                   # raw row -> canonical pipeline_run / pipeline_run_source_result
    models/                      # SQLAlchemy: pipeline, source, pipeline_run, source_result, sync_state
    repository/                  # data-access layer for the above models

  control_plane/
    registry/                                           # PIPELINE REGISTRY
      router.py  schemas.py  service.py  repository.py
      # register/configure pipelines, sources, schedules, freshness SLOs,
      # connector metadata (project ref, table name — never raw secrets)
    observability/                                       # EXECUTION HISTORY & METRICS
      router.py  schemas.py  service.py
    data_quality/
      router.py  schemas.py  service.py  repository.py
    detection/                                           # rule engine (Phase 1+ rules; interfaces fixed now)
      rules.py  service.py
    incidents/                                           # INCIDENT LIFECYCLE
      router.py  schemas.py  service.py  repository.py
      state_machine.py           # explicit transition table, see §5
    recovery/                                            # RECOVERY ORCHESTRATOR (MVP = advisory only, §6)
      router.py  schemas.py  service.py  repository.py
      actions/
        advisory_action.py        # deep-link / copyable-command catalog entries (retry, etc.) — no external call
        force_finalize_action.py  # DataOps-internal-only, zero external coupling, real automated effect
        mock_action.py            # used whenever target pipeline.is_simulated = true
      audit.py                    # append-only recovery audit trail writer
    simulation/                                          # FAILURE-SIMULATION LAB (sandboxed only)
      router.py  schemas.py  service.py
      # ^ new submodule added by this document — not in SYSTEM_DESIGN.md's original
      # tree; flagged to data-architect for awareness/sign-off, see §10.

  intelligence_plane/
    retrieval/                   # pgvector queries over past incidents (ai-engineer owns internals)
    agent/
      client.py                  # provider-independent LLM client (ai-engineer owns internals)
      investigation_service.py    # orchestration seam this doc's §4.6 contract binds to

  api/
    main.py                      # app factory, router mounting, middleware, startup/shutdown
    core/
      config.py                   # pydantic-settings: env-driven config incl. secret references
      db.py                       # async SQLAlchemy engine/session for DataOps AI's own Postgres
      logging.py                  # structured logging, request_id middleware
      pagination.py                # shared cursor-pagination helpers
    routers/                     # thin HTTP layer only; one router per bounded resource,
                                  # delegates to the owning plane's service — this is where
                                  # §4's endpoint list below physically lives
    auth/
      router.py  schemas.py  service.py  security.py   # JWT issuance/verification, scope dependencies
    scheduler/
      jobs.py                    # in-process APScheduler: per-pipeline sync + detection + reconciliation
    errors.py                    # exception types + handlers -> error envelope (§3)
    audit_log_router.py           # cross-cutting read aggregator over incidents.repository + recovery.repository

  tests/
```

### Layering convention (every plane submodule)
`router.py` (HTTP I/O, auth dependency, request/response schema
validation — physically under `api/routers/`, logically owned by the
plane submodule it delegates to) → `service.py` (business rules,
orchestration, transaction boundaries, state machine enforcement) →
`repository.py` (SQLAlchemy queries only, no business logic). Pydantic
schemas (`schemas.py`) are distinct from ORM models (`data_plane/models`)
— API contracts never leak ORM internals directly. Import rule from
`SYSTEM_DESIGN.md` §4 applies unchanged: `data_plane` imports nothing from
the other two planes; `control_plane` may read `data_plane` but not
`intelligence_plane`; only `api/` and `intelligence_plane` may import from
`intelligence_plane`.

### Where each concern lives
| Concern | Plane / submodule | Notes |
|---|---|---|
| Pipeline registry (register/configure pipelines, sources, schedules, SLOs) | `control_plane/registry` | Matches `DATA_MODEL.md` `pipeline` / `source` entities |
| Collectors (poll, dedup, reconcile) | `data_plane/collectors` + `data_plane/normalize` | Implements `docs/adr/0002-metadata-integration.md`; read-only, two independent per-pipeline strategies |
| Incident engine (detection + lifecycle) | `control_plane/detection` (rules) + `control_plane/incidents` (state machine) | State machine detail is authoritative here (§5); plane boundary fixed by `SYSTEM_DESIGN.md` §6 |
| AI investigation trigger | `intelligence_plane/agent/investigation_service.py`, exposed via `api/routers` | Orchestration contract only; agent internals are ai-engineer's `AI_AGENT_DESIGN.md` |
| Recovery orchestration | `control_plane/recovery` | Propose → approve → execute → validate → audit, human-gated, **advisory-only in MVP** (§6) |
| Failure simulation lab | `control_plane/simulation` | Writes only to `is_simulated=true` pipelines; always routes to `mock_action` |

---

## 2. Auth / authz model

### Actors
1. **Human operator** — the project owner (and, per an open question
   below, possibly a read-only portfolio-visitor role). Authenticates via
   the API; holds a role (`viewer` | `operator` | `admin`).
2. **AI investigator** — not an external actor. Runs as an internal
   service identity inside (or called synchronously/asynchronously from)
   the backend process. Never holds its own externally-issued credential;
   its actions are attributed as `actor = 'ai_agent'` in `incident_event`
   per `DATA_MODEL.md`, under the authority of whichever human/system
   triggered the investigation.
3. **Recovery executor** — not a separate human; it is a **scope**
   (`recovery:execute`) a human operator session must hold to call
   execute endpoints. Modeled as a distinct scope (not folded into
   `admin`) so a future multi-operator setup can require a different
   person for execute than for approve (maker-checker), without an API
   change — see open question in §9.

### Auth mechanism (MVP)
- JWT access token (short-lived, 15 min) + httpOnly `refresh_token`
  cookie (7 days, rotated on use). No OAuth/SSO provider for MVP — a
  small operator-account table (email + argon2 password hash) seeded
  manually; this is an internal ops tool, not a public-signup product.
- `Authorization: Bearer <access_token>` on every protected endpoint.
  `POST /api/v1/auth/refresh` reads the httpOnly cookie, not the body.
- Roles: `viewer` (read-only across all read endpoints), `operator`
  (viewer + register/configure pipelines, acknowledge/resolve incidents,
  trigger AI investigations, propose and **approve** recovery actions),
  `admin` (operator + holds `recovery:execute` scope + manages operator
  accounts + simulation lab). For a solo-operator portfolio deployment,
  one `admin` account covers everything; the role split exists so the
  design doesn't need to change if a second person (or a stricter
  maker-checker policy) is added later.
- Every protected route declares its required role/scope as a FastAPI
  dependency (`Depends(require_role("operator"))` style) — enforced
  centrally in `api/auth/security.py`, not per-handler ad hoc checks.

### Least-privilege credentials to the two pipelines' Supabase projects
- **Read path (collectors):** one read-only credential **per pipeline's
  Supabase project**, stored as a secret reference (not in DB), used only
  inside `data_plane/collectors`. Per `REPOSITORY_ANALYSIS.md`, the existing
  anon key already grants `SELECT` on `air_quality_pipeline_runs`
  (confirmed via RLS) and is presumed (unverified) to behave the same for
  `pipeline_runs`. DataOps AI additionally self-restricts at the
  application layer to **only ever query the run-metadata table** for
  each project, even though the anon key's RLS technically permits
  reading the other tables too — defense in depth, not a technical
  enforcement the anon key itself provides.
- A dedicated read-only Postgres role (scoped to just the run-metadata
  table) is preferred over the anon key if/when the project owner
  provisions one (per `adr/0002` Alternative E) — this is an operational
  request to the owner, not something DataOps AI can create itself.
- **Write/execute path (recovery):** per `SYSTEM_DESIGN.md` §7's
  "credential boundary, concretely" — DataOps AI holds **exactly the two
  read-only credentials above and nothing else** in MVP. No write/execute
  credential against either upstream pipeline exists at all, because MVP
  recovery actions are advisory-only (§6) — there is deliberately no
  "separate, more sensitive credential class" to manage yet. A future
  Phase 2+ automated-execution credential (e.g., a GitHub PAT scoped to
  `actions:write`) is called out as an explicit future option in §6, not
  provisioned now.

---

## 3. API conventions

- **Base path / versioning:** `/api/v1/...`. Additive changes (new
  optional fields, new endpoints) ship without a version bump. Breaking
  changes get `/api/v2` alongside `/api/v1` with a deprecation window
  (`Deprecation` + `Sunset` headers on the old path).
- **Pagination:** cursor-based on all list endpoints —
  `?cursor=<opaque>&limit=<n, default 50, max 200>`, response envelope
  includes `"next_cursor": "..."` or `null`. Chosen over offset pagination
  because `pipeline_run` volume is append-heavy (market_pulse: ~2,880
  rows/month) and cursor pagination stays stable under concurrent inserts.
- **Error envelope** (all 4xx/5xx), consistent across every module:
  ```json
  {
    "error": {
      "code": "INCIDENT_INVALID_TRANSITION",
      "message": "Cannot approve a recovery action that has not been proposed.",
      "details": { "current_state": "detected", "requested_transition": "approve" },
      "request_id": "a1b2c3d4"
    }
  }
  ```
  Status code mapping: `400` malformed request / failed validation,
  `401` missing/invalid/expired token, `403` authenticated but
  insufficient role/scope, `404` resource not found, `409` valid request
  but conflicts with current state (invalid state-machine transition,
  stale optimistic-concurrency token), `422` schema validation (FastAPI/
  pydantic default, normalized into the same envelope via an exception
  handler — never raw FastAPI default body), `429` rate-limited (applies
  specifically to `POST .../investigations`, see §5, to bound LLM spend),
  `502`/`503` upstream connector unavailable (a pipeline's Supabase
  project is unreachable — distinguished from `500` so the frontend can
  show "pipeline X's data source is unreachable" instead of a generic
  error).
- **Idempotency:** all state-mutating POSTs that could be safely retried
  by a flaky client (`approve`, `execute`, `acknowledge`, `resolve`,
  investigation trigger) accept an optional `Idempotency-Key` header;
  replays with the same key return the original result rather than
  re-executing.
- **Timestamps:** ISO 8601 UTC everywhere in request/response bodies.

---

## 4. Endpoints

All paths below are relative to `/api/v1`. Role column is the *minimum*
role required (higher roles always permitted). Illustrative JSON only —
not a full OpenAPI document.

### 4.1 Auth
| Method | Path | Role | Notes |
|---|---|---|---|
| POST | `/auth/login` | — | `{email, password}` → `{access_token, expires_in}` + sets refresh cookie |
| POST | `/auth/refresh` | — | reads refresh cookie → new access token |
| POST | `/auth/logout` | viewer | revokes refresh token |
| GET | `/auth/me` | viewer | `{id, email, role}` |

### 4.2 Pipeline registry
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/pipelines` | viewer | list all registered pipelines |
| POST | `/pipelines` | admin | register a new pipeline |
| GET | `/pipelines/{pipeline_id}` | viewer | detail incl. `declared_schedule`, `job_timeout_seconds`, `has_run_id_correlator` |
| PATCH | `/pipelines/{pipeline_id}` | admin | update schedule/timeout/SLO fields |
| GET | `/pipelines/{pipeline_id}/sources` | viewer | list `source` rows |
| POST | `/pipelines/{pipeline_id}/sources` | admin | register a source (e.g. `google_aq`) |
| PATCH | `/pipelines/{pipeline_id}/sources/{source_id}` | admin | e.g. toggle `is_optional` |
| GET | `/pipelines/{pipeline_id}/connector` | admin | connector metadata: `supabase_project_ref`, `run_metadata_table`, credential **reference id** (never the secret value) |
| PUT | `/pipelines/{pipeline_id}/connector` | admin | set/rotate credential reference (points at secret manager entry) |
| GET | `/pipelines/{pipeline_id}/slo` | viewer | `{max_staleness_seconds, min_success_rate_7d}` |
| PUT | `/pipelines/{pipeline_id}/slo` | admin | update SLO thresholds |

Example — register pipeline:
```http
POST /api/v1/pipelines
{
  "slug": "air_quality",
  "display_name": "Air Quality Monitoring Platform",
  "repo_url": "https://github.com/.../air-quality-monitoring-platform-main",
  "supabase_project_ref": "xxxx.supabase.co",
  "run_metadata_table": "air_quality_pipeline_runs",
  "declared_schedule": "cron: 7 * * * *",
  "declared_schedule_interval_seconds": 3600,
  "job_timeout_seconds": 900,
  "has_run_id_correlator": true
}
→ 201 Created, Location: /api/v1/pipelines/{pipeline_id}
```

### 4.3 Observability (execution history & metrics)
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/pipelines/{pipeline_id}/runs` | viewer | filters: `status`, `since`, `until`; cursor-paginated |
| GET | `/pipelines/{pipeline_id}/runs/{run_id}` | viewer | full `pipeline_run` incl. `raw_error_detail`, `source_payload` |
| GET | `/pipelines/{pipeline_id}/runs/{run_id}/sources` | viewer | `pipeline_run_source_result` rows |
| GET | `/pipelines/{pipeline_id}/metrics?window=24h\|7d\|30d` | viewer | success rate, avg duration, rows trend |
| GET | `/pipelines/{pipeline_id}/freshness` | viewer | current staleness vs. SLO — **three-way `observed_health`**, not a plain boolean (Item 5 fix, below) |
| GET | `/metrics/overview` | viewer | cross-pipeline summary for dashboard home (see §7) |

**Connector health vs. pipeline health (Item 5, architecture-review
fix).** `/freshness`'s old shape (`is_breached: bool`) conflated two
different facts: "the pipeline didn't produce a run in time" and "DataOps
AI's own collector can't currently reach the pipeline's Supabase
project to know either way." data-architect's `SYSTEM_DESIGN.md` §13
fixes this at the architecture level with a three-way join (connector
health `ok`/`error` × pipeline signal → `healthy`/`failed`/`unknown`);
this section wires that into the API:

```json
GET /api/v1/pipelines/market_pulse/freshness
{
  "pipeline_id": "market_pulse",
  "observed_health": "unknown",
  "is_breached": null,
  "connector_health": {
    "status": "error",
    "consecutive_poll_failures": 5,
    "last_successful_poll_at": "2026-12-20T08:45:00Z",
    "last_poll_error": "connection timeout"
  },
  "last_known_run_at": "2026-12-20T08:30:00Z",
  "sla_window_seconds": 900
}
```

- `observed_health` is one of `healthy` / `failed` / `unknown` —
  `unknown` means connector health is `error` (a transport/auth-layer
  failure polling the pipeline's Supabase project — timeout, connection
  error, 401/403, or an unparseable response; *not* the same as a
  well-formed response whose data says `status='failed'`, which is a
  pipeline signal and still yields `healthy`/`failed` normally,
  `SYSTEM_DESIGN.md` §13.2).
- `is_breached` is a boolean **only when `observed_health != "unknown"`**;
  when `observed_health == "unknown"`, `is_breached` is always `null` —
  **never `true`**. Rendering/alerting on `is_breached: true` when the
  real cause is "DataOps AI can't see this pipeline" is exactly the false
  alert the architecture review flagged; this null-vs-boolean contract is
  the mechanical guard against that, not just a UI convention.
- `connector_health.consecutive_poll_failures`/`last_successful_poll_at`
  are read from `sync_state` (extended fields, data-engineer's task #29)
  — surfaced here mainly for operator debugging ("how long has DataOps AI
  been blind here"), not for the frontend to re-derive `observed_health`
  itself (the API always computes and returns that field precomputed).

**Detector suppression (the actual alerting fix, not just the response
shape):** `control_plane/detection`'s freshness/absence/run-failure rules
(§1) gain a precondition — per `SYSTEM_DESIGN.md` §13.3 — checking
connector health **before** evaluating staleness for a pipeline. While
connector health is `error` past a small debounce threshold (3
consecutive failed polls, to avoid flapping on one transient blip), the
Detector **suspends** `freshness_sla_breach`/`run_failed`/`run_stuck`
evaluation for that pipeline entirely — it raises none of them — and
instead raises a new incident type, `connector_unavailable`
(`pipeline_id`, no `triggering_pipeline_run_id`, same `(pipeline_id, type,
dedup_key)` discipline as every other incident type — its own
episode-boundary `dedup_key` formula is `DATA_MODEL.md` §5.2's
`connector_unavailable` row, keyed on `last_successful_poll_at`). This is a Detector-level change, not merely a
relabeling: suppressing the rule means no misleading
`freshness_sla_breach` incident is ever created to begin with during a
connector outage, which also means the automatic AI-investigation trigger
(§4.6, §5) never fires on bad evidence for it — see §5's lifecycle note
on `connector_unavailable`'s simplified path.

Example — run detail:
```json
GET /api/v1/pipelines/air_quality/runs/9f2a...
{
  "id": "9f2a...",
  "pipeline_id": "air_quality",
  "external_run_key": "b7e4c9d2-...-uuid",
  "started_at": "2026-12-20T07:07:03Z",
  "ended_at": "2026-12-20T07:09:41Z",
  "duration_ms": 158000,
  "raw_status": "partial_success",
  "normalized_status": "partial",
  "rows_processed": 16,
  "rows_failed": 2,
  "error_summary": "2 district/stage failures (see raw_error_detail)",
  "raw_error_detail": [{"district": "Binh Thanh", "stage": "open_meteo_fetch", "error": "timeout"}],
  "sources": [
    {"source": "google_aq", "status": "scheduled", "api_calls": 0},
    {"source": "open_meteo_cams", "status": "partial_success", "api_calls": 19}
  ]
}
```

### 4.4 Data quality
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/pipelines/{pipeline_id}/data-quality/checks` | viewer | configured checks (metadata-level only — see non-goal below) |
| POST | `/pipelines/{pipeline_id}/data-quality/checks` | admin | define a check, e.g. `schema_drift` on `source_payload` keys, `null_rate_threshold` on a normalized column |
| GET | `/pipelines/{pipeline_id}/data-quality/results` | viewer | filter `since`/`until`, check results over time |

Explicit scope note (carried over from `DATA_MODEL.md` non-goals): these
checks run against **run-metadata** (`pipeline_run`,
`pipeline_run_source_result`) only — DataOps AI does not sync or
validate the pipelines' actual data tables (`crypto_prices`,
`air_quality_hourly`, etc.) in Phase 0/1 scope.

### 4.5 Incidents
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/incidents` | viewer | filters: `pipeline_id`, `lifecycle_state`, `severity`, `type`; cursor-paginated |
| POST | `/incidents` | operator | manual incident creation (system/detection job also creates these internally, not via this route) |
| GET | `/incidents/{incident_id}` | viewer | full incident incl. current `lifecycle_state` |
| GET | `/incidents/{incident_id}/timeline` | viewer | ordered `incident_event` rows |
| POST | `/incidents/{incident_id}/comments` | operator | adds an `incident_event` of `event_type='comment'` |
| POST | `/incidents/{incident_id}/acknowledge` | operator | sets the non-blocking `acknowledged` flag (does not change `lifecycle_state`, see §5) |
| POST | `/incidents/{incident_id}/unacknowledge` | operator | clears the flag |
| POST | `/incidents/{incident_id}/resolve` | operator (**admin w/ `recovery:execute` when `manual_override` is used from `recovery_failed`**, qa-security-engineer rec. R13, task #34) | → `resolved`; **always human-triggered, no system auto-resolve, for any incident type** (§5, §6 Item 7 fix) — body requires `resolution_method: automated_revalidation \| manual_override \| system_detected_recovery` and, when `manual_override`, a mandatory non-empty `resolution_reason` |
| POST | `/incidents/{incident_id}/close-no-action` | operator | → `closed_no_action` |
| POST | `/incidents/{incident_id}/reopen` | operator | `resolved`/`closed_no_action` → `reopened` → `investigating` (same two-step transition the automatic path takes, §5/`DATA_MODEL.md` §5.3 — the human call is an additional trigger into it, not a shortcut around it) |

Resolve requests (all three require a role-authenticated human — see
§5/§6 for why none is a system-initiated call):
```json
POST /api/v1/incidents/{incident_id}/resolve
{ "resolution_method": "automated_revalidation" }
→ 200 OK  (only legal when lifecycle_state == recovery_validated, else 409)

POST /api/v1/incidents/{incident_id}/resolve
{ "resolution_method": "manual_override", "resolution_reason": "Confirmed via pipeline owner's own dashboard that google_aq is back; didn't want to wait a full poll cycle." }
→ 200 OK  (legal from recovery_executing or recovery_failed; 400 if
           resolution_reason is missing/empty when resolution_method=manual_override)

POST /api/v1/incidents/{incident_id}/resolve
{ "resolution_method": "system_detected_recovery" }
→ 200 OK  (legal only for incidents that never had any recovery_action
           reach `executing` — e.g. a connector_unavailable incident
           whose connector health returned to `ok` and a reconciliation
           pass found nothing else wrong, or a run_stuck incident whose
           pipeline later produced a healthy run with no recovery action
           ever proposed; system pre-fills/suggests this call, a human
           still makes it — see §5)
```

### 4.6 AI investigation trigger + result retrieval
Per `SYSTEM_DESIGN.md` §6/§8, the **first** investigation per incident is
triggered **automatically** by the Incident Lifecycle module in-process
(`control_plane/incidents/service.py` calls
`intelligence_plane/agent/investigation_service.py` directly) the moment
an incident is created — there is no human step in that default path.
The endpoints below are for **explicit re-trigger** (after
`recovery_failed`, when the automatic run errored or the Intelligence
Plane was disabled/unavailable per `SYSTEM_DESIGN.md` §7, or from the
simulation lab) and for result retrieval, which the frontend always goes
through regardless of how a given run was triggered.

**Exception — `connector_unavailable` incidents never auto-trigger an
investigation** (Item 5 fix, §4.3): the evidence for this incident type
is just "N consecutive poll failures against our own collector," which
has nothing for the Investigation Agent to meaningfully root-cause —
spending an LLM call "explaining" that DataOps AI's own network/
credential/connector is degraded would be a wasted and potentially
misleading call (it could otherwise be tempted to speculate about the
*pipeline* being broken from evidence that only describes DataOps AI's
own blindness). The Incident Lifecycle module checks `incident.type`
before invoking the Agent: the `lifecycle_state` still moves
`detected → investigating` per the normal automatic-transition rule
(§5), but no Agent call is actually made for this one type — it just
sits in `investigating` with `ai_root_cause` permanently null until a
human acts (not a failure state; this is the designed outcome). Since no
recovery action concept applies to "DataOps AI's own collector is down"
either (there is nothing for `advisory_retry`/`force_finalize_stuck_run`
to fix here), `connector_unavailable` resolves via the generalized
`investigating → resolved` self-heal path (`resolution_method:
system_detected_recovery`, §5) once connector health returns and a
reconciliation pass confirms nothing else is wrong — never via
`root_cause_identified`/`recovery_proposed`. A human may still manually
`POST .../investigations` against one if they want to (e.g. to double-
check it isn't masking a real connector misconfiguration worth
understanding) — the exception is only on the *automatic* trigger, not a
hard block.

| Method | Path | Role | Notes |
|---|---|---|---|
| POST | `/incidents/{incident_id}/investigations` | operator | triggers a **re-run**; `202 Accepted` |
| GET | `/incidents/{incident_id}/investigations` | viewer | list all runs for this incident, incl. the automatic one |
| GET | `/investigations/{investigation_id}` | viewer | status + result when ready |

Rate limit: `POST .../investigations` (the manual re-trigger path) is
capped (default: 1 concurrent + 5/hour per incident) to bound LLM API
spend — returns `429` with `Retry-After` beyond the cap. The automatic
first-run path is inherently capped to exactly one call per incident by
construction (the idempotent incident-creation key), so it does not need
the same limiter, though a global daily LLM-spend ceiling across both
paths is recommended (owner: ai-engineer/qa-security-engineer). This
endpoint's request/response shape is the contract surface cross-reviewed
with ai-engineer (message sent, see §10).

Trigger request/response:
```json
POST /api/v1/incidents/{incident_id}/investigations
{ "trigger": "manual", "context_hint": "optional free-text operator note" }

→ 202 Accepted
{ "investigation_id": "inv_01...", "incident_id": "...", "status": "pending", "created_at": "..." }
```

Result shape (polled via GET, same shape win or lose):
```json
{
  "investigation_id": "inv_01...",
  "incident_id": "...",
  "status": "pending" | "running" | "completed" | "failed",
  "started_at": "...",
  "completed_at": "...",
  "model": "<provider/model id, versioned>",
  "root_cause": {
    "hypothesis": "Open-Meteo batch endpoint timed out for 2 of 18 districts; CAMS fallback not triggered because batch partially succeeded.",
    "confidence": 0.72,
    "evidence": [
      {"type": "pipeline_run_field", "ref": "raw_error_detail[1]"},
      {"type": "external_source_status", "ref": "open_meteo CAMS, 2026-12-20T07:08Z, HTTP 504"}
    ]
  },
  "recommended_actions": [
    {"action_type": "advisory_retry", "rationale": "Open-Meteo transient 504s are retry-safe per existing backoff logic.", "confidence": 0.8,
     "target": {"pipeline_id": "air_quality", "run_id": "9f2a..."}}
  ],
  "reasoning_trace": [ { "step": 1, "tool": "get_run_detail", "summary": "..." } ],
  "error": null
}
```
`recommended_actions[i].target` (adopted from ai-engineer's
`AI_AGENT_DESIGN.md` §3) lets a `{pipeline_id, run_id}` be copied
directly into `POST /recovery-actions`'s own `target` field (§4.7)
without the human/UI reconstructing it. `root_cause` and
`recommended_actions` are written back onto
`incident.ai_root_cause` (jsonb, per `DATA_MODEL.md`) and an
`incident_event` of `event_type='hypothesis'` is appended with
`actor='ai_agent'` on completion — this is the integration seam with the
incident timeline.

### 4.7 Recovery workflow
MVP recovery is **advisory-only** against either upstream pipeline — see
§6 for why (this is `SYSTEM_DESIGN.md`'s decision, adopted here, not an
independent choice). The propose → approve → execute → validate → audit
API surface exists in full regardless, so the state machine, audit trail,
and human-gating are real and demonstrable; only the *effect* of
`execute` differs by `action_type` (§6).

| Method | Path | Role | Notes |
|---|---|---|---|
| POST | `/incidents/{incident_id}/recovery-actions` | operator | **propose** (by human or copied from an AI `recommended_actions` entry) |
| GET | `/incidents/{incident_id}/recovery-actions` | viewer | list proposals for this incident |
| GET | `/recovery-actions/{action_id}` | viewer | full detail incl. audit trail summary |
| POST | `/recovery-actions/{action_id}/approve` | operator | human approval gate — **required before execute** |
| POST | `/recovery-actions/{action_id}/reject` | operator | terminal, with reason |
| POST | `/recovery-actions/{action_id}/execute` | **admin (`recovery:execute` scope)** | only legal from `approved` state; for `advisory_retry` this *records a human attestation* that the action was carried out manually outside DataOps AI (§6) — it never calls an external API |
| POST | `/recovery-actions/{action_id}/validate` | operator or system | **incident-specific** post-recovery check against the originally-affected source(s), not generic run status — see §6 Item 7 |
| GET | `/recovery-actions/{action_id}/audit` | viewer | append-only audit entries |
| GET | `/audit-log` | admin | global cross-cutting audit log, filterable |

Propose request:
```json
POST /api/v1/incidents/{incident_id}/recovery-actions
{
  "action_type": "advisory_retry",
  "target": {
    "pipeline_id": "air_quality",
    "run_id": "9f2a...",
    "affected_source_keys": ["google_aq"]
  },
  "params": {},
  "proposed_by": "ai_agent",
  "source_investigation_id": "inv_01..."
}
→ 201 Created, status: "proposed"
→ body also includes a "deep_link" the UI renders once approved, see §6:
  { "deep_link": "https://github.com/<owner>/air-quality-monitoring-platform-main/actions/workflows/update-air-quality.yml",
    "copyable_command": "gh workflow run update-air-quality.yml --repo <owner>/air-quality-monitoring-platform-main" }
```
`target.affected_source_keys` is **server-computed at propose time**, not
client-supplied data to trust blindly: when the incident has a
`triggering_pipeline_run_id`, the service reads that run's
`pipeline_run_source_result` rows and takes every `source.key` whose
`status` was not healthy, freezing that list onto the recovery action so
later validation (§6) always checks against "what we were actually trying
to fix," even if the incident's live evidence changes in the meantime. A
caller may narrow (never widen) this list when proposing — e.g. to scope
a retry to one source deliberately — but may not invent a key absent from
the triggering run's own source results. For incidents with no
`triggering_pipeline_run_id` (freshness/absence, schema-drift incidents
per `DATA_MODEL.md`), `affected_source_keys` is an empty array by
construction, and validation falls back to a freshness-based rule (§6).

Supported `action_type` values (MVP, see §6 for why this list is
deliberately narrow and why it is advisory except one entry):
`advisory_retry` (surfaces a deep link / copyable `gh` CLI command to the
pipeline's own GitHub Actions UI; DataOps AI makes no external call),
`force_finalize_stuck_run` (DataOps-internal-only, a real automated
effect, but zero external coupling — only touches DataOps AI's own DB;
validates against freshness, not a source, since it doesn't claim to fix
any source — see §6), `acknowledge_and_monitor` (no-op, closes the loop
without any effect; has no automated validation path at all — see §6).

Validate response (full algorithm in §6 point 5):
```json
POST /api/v1/recovery-actions/{action_id}/validate
→ 200 OK
{
  "recovery_action_id": "ra_01...",
  "status": "validated",
  "validation_result": "original_source_recovered",
  "checked_source_keys": ["google_aq"],
  "checked_against_run_id": "b7e4...",
  "other_unhealthy_sources_in_checked_run": [],
  "checked_at": "2026-12-20T11:40:00Z"
}
```
A case where a *different* source newly failed, which does not block
this action's own validation but is still surfaced (§6 point 5.c):
```json
{
  "status": "validated",
  "validation_result": "original_source_recovered",
  "checked_source_keys": ["google_aq"],
  "other_unhealthy_sources_in_checked_run": ["open_meteo_cams"]
}
```
A case where the originally-affected source is still failing (fails
validation regardless of the run's own aggregate status):
```json
{
  "status": "failed",
  "validation_result": "original_source_still_failing",
  "checked_source_keys": ["google_aq"],
  "other_unhealthy_sources_in_checked_run": []
}
```

### 4.8 Failure-simulation lab (sandboxed only)
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/simulation/scenarios` | operator | canned scenarios: `stuck_run`, `partial_failure_streak`, `schema_drift`, `freshness_sla_breach` |
| POST | `/simulation/runs` | operator | starts a scenario against a synthetic `is_simulated=true` pipeline |
| GET | `/simulation/runs/{sim_run_id}` | viewer | status + resulting simulated incident id |
| DELETE | `/simulation/runs/{sim_run_id}` | operator | cleanup — deletes the synthetic pipeline_run/incident rows |

Hard boundary (enforced in `control_plane/simulation/service.py` and
re-checked in `control_plane/recovery/service.py` before every execute call):
a simulation always creates/uses a `pipeline` row with `is_simulated =
true`; the recovery service **looks up `is_simulated` before selecting an
action implementation** and routes any action against a simulated
pipeline to `control_plane/recovery/actions/mock_action.py`, regardless
of what `action_type` was requested. This matters even though MVP
recovery is already advisory-only against real pipelines (§6) — it is
the invariant that keeps simulation-lab actions from ever being confused
with (or accidentally performing) `force_finalize_stuck_run`'s real,
automated effect against a non-simulated incident, and it is the seam a
future Phase 2+ automated executor must also respect. This is a
service-layer invariant, not merely a UI convention — any real executor
added later must itself refuse to run against a pipeline flagged
`is_simulated`, as defense in depth.

---

## 5. Incident lifecycle state machine

This is the authoritative lifecycle design (data-architect's
`SYSTEM_DESIGN.md` only sketches the plane boundary this lives in, and
fixes that the automatic-investigation and advisory-recovery decisions
below must hold — the full transition table is this document's own). It
is a superset of `DATA_MODEL.md`'s coarse `incident.status` enum (`open`
\| `acknowledged` \| `resolved`) — the new `lifecycle_state` field below
is additive, and `acknowledged` becomes a separate boolean flag
(`acknowledged_by`/`acknowledged_at`) rather than a mutually-exclusive
state, precisely because it must be settable "alongside" the automatic
`investigating` transition (`SYSTEM_DESIGN.md` §6) without blocking it; a
mapping to the existing coarse `status` is given so no breaking migration
is required.

| `lifecycle_state` | Maps to coarse `status` |
|---|---|
| `detected` | `open` (or `acknowledged` if the flag is set) |
| `investigating` | `open` (or `acknowledged` if the flag is set) |
| `root_cause_identified` | `open` |
| `recovery_proposed` | `open` |
| `recovery_approved` | `open` |
| `recovery_executing` | `open` |
| `recovery_failed` | `open` |
| `recovery_validated` | `open` |
| `resolved` | `resolved` |
| `closed_no_action` | `resolved` |
| `reopened` → re-enters `investigating` | `open` |

Per `SYSTEM_DESIGN.md` §6/§8, the Incident Lifecycle module invokes the
Investigation Agent **automatically, intended to run once**, immediately
on `detected → investigating` — this is not a human-gated step in the
default path. Per the Item 8 correction (`SYSTEM_DESIGN.md` §14/§11.2,
`adr/0001`), this project makes no "exactly once" claim anywhere,
including here: the trigger call itself is **at-least-once** (a backend
restart between the lifecycle transition and the agent invocation, or the
startup-reconciliation sweep for incidents stuck in `investigating` with
no `investigation` row, can both re-attempt it), made safe by a concrete
mechanism — a unique constraint on `investigation (incident_id,
trigger_type)` where `trigger_type='automatic'`, so a retried trigger
attempt's `INSERT` is rejected/no-ops rather than spawning a second
concurrent investigation for the same incident. `acknowledged` is
therefore modeled as a **non-blocking
human triage marker** (an `acknowledged_by`/`acknowledged_at` flag a human
can set from any pre-terminal state) rather than a state the automatic
transition must pass through or wait on — it can be set "alongside"
`investigating`, matching `SYSTEM_DESIGN.md` §6's own wording. The coarse
`DATA_MODEL.md` status (`open`/`acknowledged`/`resolved`) is derived as:
`resolved`/`closed_no_action` → `resolved`; else if the `acknowledged`
flag is set → `acknowledged`; else → `open`.

```mermaid
stateDiagram-v2
    [*] --> detected: system (detection job, after sync)

    detected --> investigating: automatic (system) — Incident Lifecycle\ninvokes Investigation Agent immediately, once
    detected --> closed_no_action: human (false positive, pre-empts investigation)

    note left of detected
      acknowledged is a boolean flag, not a state:
      a human may set/unset it from any pre-terminal
      state without blocking the transitions below
    end note

    investigating --> root_cause_identified: AI completes with a hypothesis
    investigating --> investigating: AI investigation fails/retried (manual re-trigger)
    investigating --> closed_no_action: human (investigation shows false positive)
    investigating --> resolved: human resolve\n(resolution_method=system_detected_recovery;\nno recovery_action was ever proposed, e.g. connector_unavailable\nor a self-healed run_stuck/run_failed incident, §4.3/§4.6)

    root_cause_identified --> recovery_proposed: AI recommended_actions or human proposes
    root_cause_identified --> closed_no_action: human (false positive / was never a real problem)
    root_cause_identified --> resolved: human resolve\n(resolution_method=system_detected_recovery;\na REAL problem that fixed itself before any recovery_action was proposed)

    recovery_proposed --> recovery_approved: human approve (execute scope not required to approve)
    recovery_proposed --> closed_no_action: human reject + close

    recovery_approved --> recovery_executing: human with execute scope calls POST execute
    recovery_approved --> recovery_proposed: approval revoked before execute (human)

    recovery_executing --> recovery_validated: automated revalidation passes\n(originally-affected source(s) now healthy, §6)
    recovery_executing --> recovery_failed: execution errors, or originally-affected\nsource(s) still unhealthy (§6)
    recovery_executing --> resolved: human (operator) manual_override\n(bypasses waiting on automated revalidation; reason required, audited)

    recovery_failed --> recovery_proposed: human proposes a new/different action
    recovery_failed --> investigating: human requests re-investigation
    recovery_failed --> resolved: human (admin, execute scope) manual_override\n(overrides a failed verdict; reason required, audited)

    recovery_validated --> resolved: human resolve\n(resolution_method=automated_revalidation)

    resolved --> reopened: system (re-detection hits same dedup_key, DATA_MODEL.md §5.3)\nor human via POST /reopen
    closed_no_action --> reopened: system (re-detection hits same dedup_key, DATA_MODEL.md §5.3)\nor human via POST /reopen
    reopened --> investigating: system re-enters investigation

    resolved --> [*]
    closed_no_action --> [*]
```

`resolved` is reached in exactly three ways, **all always
human-triggered — there is no system auto-resolve, for any incident
type** (this replaces an earlier draft of this diagram that had "system
auto-resolve after validation window" on the `recovery_validated →
resolved` edge, which directly contradicted the "Human-only: ...
resolve" line in the transition-authority summary below; that
contradiction is the Item 7 architecture-review finding this revision
fixes — see §6 for the full writeup):
1. `resolution_method: automated_revalidation` — the normal recovery-flow
   path, only reachable once `recovery_validated` has been reached by the
   automated per-source check (§6).
2. `resolution_method: manual_override` — a human explicitly bypasses
   automated revalidation. Two cases, deliberately held to **different
   role bars** (qa-security-engineer recommendation R13, task #34,
   applied here): from `recovery_executing` — *waiting on* the check,
   not overriding one — because they have independent out-of-band
   confirmation and don't want to wait for the next poll cycle; `operator`
   is sufficient, same as the automated path. From `recovery_failed` —
   *overriding* the system's own "still broken" verdict — requires
   `admin` with the `recovery:execute` scope, the same bar `/execute`
   itself already requires (§2), since overturning a failed safety check
   is a materially different, higher-stakes action than simply not
   waiting for one that hasn't run yet. Both require a mandatory
   `resolution_reason`.
3. `resolution_method: system_detected_recovery` — for incidents that
   **never had a `recovery_action` reach `executing`** (no recovery
   workflow was ever used), where the system's own detection/collector
   signal independently confirms the underlying problem is gone: a
   `connector_unavailable` incident whose connector health returned to
   `ok` and a reconciliation pass found nothing else wrong (§4.3), or a
   `run_failed`/`run_partial_streak`/`run_stuck` incident whose pipeline
   later produced a healthy run entirely on its own (e.g. the upstream
   pipeline's *own* retry/backoff/lookback-window logic fixed it, per
   `REPOSITORY_ANALYSIS.md`) before any human proposed a recovery action.
   This is **distinct from `closed_no_action`**, which means "this was
   never a real problem" (false positive) — `system_detected_recovery`
   means "this was a real, confirmed problem, and it is now independently
   confirmed fixed," just without DataOps AI's own recovery workflow
   having been the thing that fixed it. Both labels are deliberately kept
   apart so an operator (or a later metrics rollup) can distinguish
   "we over-alerted" from "it fixed itself" — collapsing them would hide
   a real signal.

All three require a human-authenticated `resolve` call and go through the
identical audit trail (§6) — "bypassing the automated re-check" (2) or
"the system doing the detection work but not the clicking" (3) is not
"bypassing human approval": the human-approval gate this project treats
as non-negotiable is **approve → execute**, before any production-
affecting action happens (§6 point 1), which only applies to incidents
that entered the recovery workflow at all. `resolve` in every case only
ever closes DataOps AI's own incident record after the fact and triggers
no action against either upstream pipeline, so none of these three paths
weakens that gate.

Transition authority summary:
- **System-only:** `[*] → detected` (detection job after each
  collector sync/reconciliation pass — Phase 1+ detection rules, this
  document only fixes the states they write into). Per the Item 5 fix
  (§4.3), the detection pass itself is preconditioned on connector
  health: while a pipeline's connector health is `error` past the
  debounce threshold, the detector suspends
  `freshness_sla_breach`/`run_failed`/`run_stuck` evaluation for that
  pipeline and raises `connector_unavailable` instead — the states this
  document fixes are unaffected, only *which* incident type the detector
  is allowed to write. **Also system-only:** `resolved`/`closed_no_action`
  → `reopened` when a re-run detection pass computes a `dedup_key` that
  matches an existing terminal incident (`DATA_MODEL.md` §5.3's uniform
  reopen rule, above) — this is the *normal* way an incident reopens and
  requires no human action.
- **Human-only:** `acknowledge`, `reject`, `close-no-action`, `approve`,
  `execute` (scope-gated), `resolve` (**always**, all three
  `resolution_method` values — no system path reaches `resolved`
  directly). Recovery approval and execution are **never**
  automatic, regardless of AI confidence — this is the hard boundary from
  the task brief (§6). **`reopen` (the `POST .../reopen` endpoint, §4.5)
  is human-only, but is an additional, independent path to the same
  `reopened` state the system-only bullet above already reaches
  automatically** — it exists for an operator with out-of-band reason to
  reopen before the next detection pass would.
- **Automatic-by-default, human-triggerable for re-runs:** the initial
  investigation is invoked by the system (§4.6); a human may additionally
  propose a recovery action (AI proposes only via `recommended_actions`,
  which a human must still separately `POST .../recovery-actions` to
  formally propose — the AI does not write directly to the
  `recovery_actions` table).
- **System-only (post-trigger):** `recovery_executing → recovery_validated
  / recovery_failed` is *decided* by the automated per-source
  revalidation check (branch on `pipeline.is_simulated` first, §6 point
  5.b/`SYSTEM_DESIGN.md` §12.5; then either re-poll the real pipeline's
  connector or read the simulation's already-written synthetic rows,
  compare against `target.affected_source_keys`, §6) — the check itself
  runs without a human vote — but the **next** state from there is always a
  separate, subsequent human `resolve`/`manual_override`/`reopen` call,
  never an automatic continuation of what the check decided.

**Idempotency, dedup, and reopen-vs-new (per `DATA_MODEL.md` §5, not
redefined here — restated as `control_plane/incidents`'s responsibility,
`SYSTEM_DESIGN.md` §6):** `incident` creation is keyed on `(pipeline_id,
type, dedup_key)`, where `dedup_key` is a non-null column computed once at
creation time by the Detector (run-triggered types — `run_failed`,
`run_stuck` — key on `triggering_pipeline_run_id` itself; episode-based
types — `freshness_sla_breach`, `schema_drift`, `run_partial_streak`,
`connector_unavailable` — key on a deterministic `uuid5` of an
episode-boundary fact already in `pipeline_run`/`sync_state`; formulas in
`DATA_MODEL.md` §5.2). This replaces the earlier, broken
`triggering_pipeline_run_id`-keyed constraint, which could never actually
deduplicate the types that have no single triggering run (NULL ≠ NULL in
a SQL unique index, `DATA_MODEL.md` §5.1).

Every detection-pass hit on an existing `dedup_key` for `(pipeline_id,
type)` resolves through one uniform rule, not a per-state-machine special
case (`DATA_MODEL.md` §5.3 — `control_plane/incidents` takes a `SELECT ...
WHERE pipeline_id = :p AND type = :t AND dedup_key = :k FOR UPDATE` row
lock first, so a concurrent detection pass racing the same key cannot
double-insert or double-reopen):
1. No existing row → `INSERT` a new `incident` at `detected`, as above.
2. An existing row whose `lifecycle_state` is **non-terminal** (anything
   other than `resolved`/`closed_no_action`) → no-op; this is the
   duplicate suppression this constraint exists for.
3. An existing row whose `lifecycle_state` is **terminal** → the
   **automatic** reopen path: `control_plane/incidents` sets
   `lifecycle_state = reopened` (which immediately advances to
   `investigating`, per the diagram below) and appends an
   `incident_event(event_type='detected', detail={"reopened": true})` —
   this is a **system** transition, driven by re-detection landing on the
   same episode's key, not a human action. The `POST
   /incidents/{incident_id}/reopen` endpoint (§4.5) is a separate,
   additional **human**-initiated path to the same `reopened` state, for
   an operator who has out-of-band reason to reopen before the next
   detection pass would do so itself (e.g. independent confirmation the
   problem recurred) — both paths land on the same state and the same
   `(pipeline_id, type, dedup_key)` row, they just differ in who/what
   triggers the transition.

The service layer in `control_plane/incidents` enforces the `(pipeline_id,
type, dedup_key)` uniqueness as a DB unique constraint + upsert-or-ignore,
not merely an application check, and owns steps 1–3 above — the Detector
only computes `dedup_key` and fires the rule; it stays a stateless,
side-effect-free rule evaluator (`SYSTEM_DESIGN.md` §6).

---

## 6. Recovery execution boundaries & approval flow

### Hard boundaries (non-negotiable, per task brief)
1. **No unrestricted autonomous execution.** The AI investigator can
   *recommend* a `recovery-action` (via its `recommended_actions` result
   field) but cannot call `/approve` or `/execute` — those endpoints
   require a human-authenticated session; there is no service account or
   API key that can call them on the AI's behalf.
2. **Approve and execute are separate transitions**, not combined into
   one call, even though the same human/role may perform both — this
   preserves an explicit, auditable "I reviewed this" moment distinct
   from "I pulled the trigger," and leaves room for a future
   maker-checker policy (different person required) without an API
   change (see open question in §9).
3. **MVP recovery against either upstream pipeline is advisory-only — no
   automated write/execute credential exists at all.** This adopts
   `SYSTEM_DESIGN.md` §2/§7/§9 as authoritative rather than designing an
   independent executor: DataOps AI holds **zero** write credential
   against either pipeline in MVP (not even a narrowly-scoped one). The
   `action_type` catalog is narrow and enumerated (not an arbitrary
   command executor) and every entry is one of two kinds:
   - **Advisory (no DataOps AI-initiated external effect):**
     `advisory_retry` — the propose step computes a deep link into the
     affected pipeline's own GitHub Actions UI (and an equivalent
     copyable `gh workflow run ...` CLI command) for the human to use
     *themselves*, outside DataOps AI, exactly as `SYSTEM_DESIGN.md` §2
     specifies ("surfaced as a copyable command or a link to the Actions
     UI"). The `/execute` call for this `action_type` does not reach
     GitHub at all — it **records a human attestation** ("I performed
     this retry externally, at this time") and moves the recovery action
     to `executing` purely as DataOps-internal bookkeeping, so the
     approval/audit trail and the subsequent `/validate` step work
     identically whether or not the effect itself was automated. This
     relies on each pipeline's own existing retry-safety properties
     (idempotent upserts, lookback windows) — DataOps AI does not invent
     new ones, it just surfaces the right next action to a human.
   - **Automated, but zero external coupling:**
     `force_finalize_stuck_run` → DataOps-internal-only: marks a `stuck`
     `pipeline_run` row as manually closed in **DataOps AI's own**
     database. No call to either Supabase project or GitHub. Still
     requires approve+execute and is fully audited, because misuse could
     mask a genuinely still-broken pipeline.
   - `acknowledge_and_monitor` → no effect at all; exists so "the
     recommended response is to just watch it" is representable in the
     same workflow instead of being a special case.
   - **Explicitly out of MVP scope, and not merely deferred for lack of
     automation:** a true `backfill`/`replay` action that re-runs a
     pipeline over an arbitrary past date range. Neither pipeline's
     GitHub Actions workflow currently accepts a date-range
     `workflow_dispatch` input (not found in either repo per
     `REPOSITORY_ANALYSIS.md`); adding one would itself be a
     pipeline-side change. MVP recovery instead leans on each pipeline's
     existing self-healing windows (Air Quality's 4h Google lookback,
     Open-Meteo's `past_days:1`) and repeated `advisory_retry` attestations.
     Flagged as an explicit open question in §9.
   - **Phase 2+ option, explicitly not built now** (matching
     `SYSTEM_DESIGN.md` §2's "automated recovery... flagged as a Phase 2+
     option"): `advisory_retry` could be upgraded to a real automated
     action that calls GitHub's `workflow_dispatch` API directly, using a
     fine-grained PAT scoped to only `actions:write` on one repo. This
     would need its own ADR (new credential class, new blast-radius
     analysis) before being built — this document only reserves the seam
     (`control_plane/recovery/actions/` already separates "how the action
     is proposed/approved/audited" from "what `/execute` actually does"
     per `action_type`, so adding a real executor later is additive, not
     a rework).
4. **Credential footprint stays exactly what `SYSTEM_DESIGN.md` §7
   already fixed:** two read-only Supabase credentials, nothing else.
   MVP recovery introduces no new secret, so there is nothing additional
   to isolate — restated here only so the two documents don't drift.
5. **Post-recovery validation is incident-specific, mandatory before the
   automated path to `resolved`, and explicitly bypassable only through
   an audited manual path (Item 7, architecture-review fix).** Executing
   an action moves the incident to `recovery_executing`, never directly
   to `resolved`.

   **What the original design got wrong, concretely:** an earlier draft
   validated by checking whether a subsequent run's *aggregate*
   `normalized_status` reached `succeeded`/`partial`. That is wrong in
   both directions: (a) a run can be aggregate `partial`/`succeeded`
   while the *specific source this recovery action targeted* is still
   failing (e.g. `google_aq` was the incident, and it's still down, but
   `open_meteo_cams` alone is now enough to make the run "partial") —
   this would have falsely validated a recovery that didn't recover
   anything; (b) conversely, a run can be aggregate `partial`/`failed`
   because a *different, previously-healthy* source broke in the
   meantime, while the originally-affected source is now fine — this
   would have falsely failed a recovery that actually worked. Both
   directions are architecture-review findings this revision fixes.

   **Revised algorithm, run by `POST .../validate`** (human-triggered, or
   the scheduler auto-calls it once after a configurable delay — either
   way the *check* runs automatically; only the subsequent `resolve` is
   always human, per §5):
   a. Read `recovery_action.target.{pipeline_id, run_id,
      affected_source_keys}` (§4.7 — `affected_source_keys` was frozen at
      propose time from the triggering run's non-healthy
      `pipeline_run_source_result` rows).
   b. **Branch on `pipeline.is_simulated` before any connector
      construction — gap found by qa-security-engineer's preliminary #27
      review, requirement from data-architect's `SYSTEM_DESIGN.md` §12.5,
      same branch-before-lookup discipline as §12.2's recovery dispatch
      (this is a separate code path from that dispatch map, so it needed
      its own explicit branch rather than inheriting one):**
      - **`is_simulated = true`:** never attempt a connector poll — there
        is no credential to construct one from (a simulated pipeline
        cannot have a `pipeline_connector_credential` row at all: the
        table's composite FK to `pipeline(id, is_simulated)` plus
        `CHECK (pipeline_is_simulated = false)` makes this schema-level,
        not just absent-by-convention — `DATA_MODEL.md` §3/§7.3,
        `SYSTEM_DESIGN.md` §12.3) and this project
        holds exactly two read-only credentials, neither simulated
        (`CLAUDE.md`). Instead, read `pipeline_run_source_result` rows
        directly from the database — the same synthetic rows
        `control_plane/simulation` already wrote for this scenario —
        filtered by `pipeline_id`/`run_id` and `started_at` after the
        action's `executed_at`. Steps c/d/e below run unchanged against
        these rows; this keeps a simulated recovery action's
        propose→approve→execute→validate loop fully exercisable end to
        end (needed for §15's public demo narrative), not merely
        safely-erroring. As a defense-in-depth backstop in case this
        branch is ever skipped in implementation, data-architect has also
        centralized connector construction behind a single `get_connector
        (pipeline)` factory that raises if `pipeline.is_simulated=true`
        (re-read from DB) — so an unguarded call fails loudly rather than
        silently doing something real, but this branch is what makes
        simulated validation actually work, not just fail safe.
      - **`is_simulated = false`:** poll the pipeline's real connector
        (read-only, as always) for runs with `started_at` after the
        action's `executed_at`.
   c. **If `affected_source_keys` is non-empty** (the common case — a
      `run_failed`/`run_partial_streak`/`run_stuck` incident with a
      specific triggering run): take the most recent *closed* (non-
      `running`) run since execution and check **only** the
      `pipeline_run_source_result` rows matching those keys.
      - All listed sources now healthy (`ok`/`succeeded`, or
        Market-Pulse's boolean `true` mapped per `DATA_MODEL.md`) →
        `recovery_validated`, `validation_result: "original_source_recovered"`.
        If some *other*, non-listed source is unhealthy in that same run,
        that fact is still surfaced in the validation detail (so it isn't
        silently hidden — it may well deserve its own new incident via
        the normal detection pass) but it does **not** block this
        recovery action's own validation, since that source was never
        what this action claimed to fix.
      - Any listed source still unhealthy → `recovery_failed`,
        `validation_result: "original_source_still_failing"`, naming
        exactly which key(s) are still bad — regardless of the run's own
        aggregate status.
      - No closed run has landed yet since execution → stays
        `recovery_executing` (`validation_result: "pending"`), not a
        failure yet, bounded by a grace window (default: 2× the
        pipeline's `declared_schedule_interval_seconds`) after which an
        unresolved `pending` escalates to `recovery_failed` with
        `validation_result: "no_subsequent_run_observed"`.
   d. **If `affected_source_keys` is empty** (freshness/absence or
      schema-drift incidents with no `triggering_pipeline_run_id`, and
      `force_finalize_stuck_run` regardless of incident type, since that
      action never claims to fix a specific source — only that DataOps
      AI's own stuck-row bookkeeping was wrong): fall back to a freshness
      check — has at least one new run for this pipeline landed within
      its declared SLO since execution? Yes → `recovery_validated`,
      `validation_result: "freshness_recovered"`; no (within the same
      grace window as (c)) → `recovery_failed`,
      `validation_result: "still_stale"`.
   e. **`acknowledge_and_monitor` has no automated validation path at
      all** — there is nothing to re-poll for, since no action was taken.
      `/validate` on this `action_type` returns `validation_result:
      "not_applicable"` immediately; the only way such an incident reaches
      `resolved` is a human `manual_override` (below).

   **Manual override — an explicit, audited bypass, not a silent one:** a
   human may call `POST /incidents/{id}/resolve` with
   `resolution_method: "manual_override"` directly from `recovery_executing`
   or `recovery_failed` (§5's diagram), skipping or overriding the
   automated check above — e.g. because they have independent
   out-of-band confirmation, or judge a `recovery_failed` verdict to have
   been a false negative (a known risk given Market Pulse's coarser
   per-source evidence, `REPOSITORY_ANALYSIS.md`). **Role bar depends on
   which state it's called from** (qa-security-engineer rec. R13, task
   #34): `operator` from `recovery_executing` (not waiting on a check that
   hasn't run yet), `admin`/`recovery:execute` from `recovery_failed`
   (overriding a check that *did* run and *did* say "still broken") —
   matching `/execute`'s own bar, since overturning a failed verdict is a
   materially higher-stakes action than merely not waiting for one. This
   call requires a mandatory, non-empty `resolution_reason` string, is
   recorded on the resolving `incident_event` exactly like the automated
   path (`resolution_method: "automated_revalidation"`), and goes through
   the identical audit trail (point 6 below) — **the bypass is of the
   automated re-poll, never of human review or of the audit log.** This
   does not contradict the "mandatory human approval before any
   production-affecting action" boundary (point 1 above): that boundary
   governs `approve`→`execute` — the step that actually causes (or, for
   `advisory_retry`, attests to) an effect — which stays unconditionally
   human-gated either way. `resolve`/`manual_override` only closes
   DataOps AI's own incident record after the fact and triggers no
   further action against either upstream pipeline, so it is a different
   gate for a different purpose, not a weaker version of the same one.
6. **Full audit log**, append-only, one row per transition
   (`recovery_action_id, from_state, to_state, actor, occurred_at,
   detail`), surfaced via `/recovery-actions/{id}/audit` and the global
   `/audit-log` — this is what `incident_event` already models at the
   incident level (`DATA_MODEL.md`); recovery actions get their own
   table because they carry execution-specific detail (the deep link
   shown, the human attestation text, which operator approved vs.
   executed, the per-source `validation_result` from point 5, the
   `resolution_method`/`resolution_reason` on resolution, etc.) that
   doesn't belong in the generic incident timeline, but every recovery
   transition **also** appends a summarized `incident_event` so the
   incident timeline reads as one coherent story without needing a join.

### Approval flow (sequence)

```mermaid
sequenceDiagram
    participant Agent as Investigation Agent (internal, auto-triggered)
    participant Op as Human Operator (JWT, role=operator)
    participant Adm as Human Operator (JWT, role=admin, recovery:execute)
    participant API as FastAPI (control_plane/recovery)
    participant DB as DataOps AI DB
    participant GH as GitHub Actions UI (human-operated, not called by DataOps AI)
    participant Conn as Read-only connector (pipeline's Supabase)

    Note over Agent,API: incident created -> Incident Lifecycle auto-invokes Agent (§4.6, §5)
    Agent->>API: investigation result incl. recommended_actions
    API->>DB: write incident.ai_root_cause + incident_event(hypothesis)
    Op->>API: POST /recovery-actions (propose "advisory_retry", from recommended_actions)
    API->>DB: read triggering run's pipeline_run_source_result\n-> freeze target.affected_source_keys (e.g. ["google_aq"])
    API->>DB: insert recovery_action(status=proposed, target, deep_link, copyable_command)
    Op->>API: POST /recovery-actions/{id}/approve
    API->>DB: validate state==proposed, else 409
    API->>DB: update status=approved, append audit row
    Note over Op,GH: human opens the deep link / runs the copyable command THEMSELVES
    Op->>GH: (manual) re-run workflow
    GH-->>Op: workflow re-run started
    Adm->>API: POST /recovery-actions/{id}/execute (attestation: "performed externally at <time>")
    API->>DB: validate state==approved AND requester has recovery:execute, else 403/409
    API->>DB: update status=executing, append audit row (no external call made by API)
    Note over API,Conn: after delay (scheduler) or human-triggered
    Op->>API: POST /recovery-actions/{id}/validate
    API->>Conn: poll runs for this pipeline since executed_at (read-only)
    Conn-->>API: new pipeline_run + pipeline_run_source_result rows
    API->>API: check ONLY target.affected_source_keys\n(google_aq) healthy? ignore other sources' status
    alt originally-affected source(s) now healthy
        API->>DB: status=validated, validation_result=original_source_recovered, append audit row + incident_event
        Op->>API: POST /incidents/{id}/resolve (resolution_method=automated_revalidation)
        API->>DB: incident.lifecycle_state=resolved
    else originally-affected source(s) still unhealthy
        API->>DB: status=failed, validation_result=original_source_still_failing, append audit row + incident_event
        Note over Adm,API: overriding a FAILED verdict requires admin/execute scope (R13), audited:
        Adm->>API: POST /incidents/{id}/resolve (resolution_method=manual_override, resolution_reason="...")
        API->>DB: validate requester has recovery:execute scope, else 403
        API->>DB: incident.lifecycle_state=resolved (bypass recorded, not silent)
    end
```

For `force_finalize_stuck_run` the flow is identical through `approve`,
but `/execute` performs the real DataOps-internal DB update itself (no
human-operated external step in the middle) before moving to `executing`
— the only `action_type` in MVP where `/execute` has a real, automated
side effect, and that side effect never leaves DataOps AI's own database.
Its `/validate` step also differs: since `target.affected_source_keys` is
always empty for this `action_type` (§4.7, §6 point 5.d), the check is
"has a new run for this pipeline landed within its declared SLO since
execution" (`validation_result: freshness_recovered` /
`still_stale`), not a per-source check. For `acknowledge_and_monitor`,
`/validate` short-circuits to `validation_result: not_applicable` with no
connector poll at all (§6 point 5.e); the only path to `resolved` for
that `action_type` is a human `manual_override`.

---

## 7. Frontend integration contract

Shape of data the Next.js dashboard (and a future frontend dev) consumes
— not a full OpenAPI spec, but the contract surface a UI would be built
against:

- **Dashboard home:** `GET /metrics/overview` — one call, array of
  per-pipeline summaries: `{pipeline_id, display_name, normalized_status
  (of latest run), observed_health: healthy|failed|unknown,
  freshness.is_breached (boolean|null — null when observed_health is
  "unknown", §4.3), open_incident_count, last_synced_at}`. Mirrors the
  portfolio frontend's existing per-section `status: 'ok'|'error'`
  convention (`REPOSITORY_ANALYSIS.md` §3) so the pattern is familiar,
  extended with incident counts DataOps AI adds. **UI contract (Item 5
  fix):** `observed_health: "unknown"` must render as a visually distinct
  third state — e.g. a grey "collection degraded" badge — never folded
  into the same red "failed" treatment as `observed_health: "failed"`.
  This is the whole point of the three-way state (§4.3): a viewer must be
  able to tell "this pipeline is broken" apart from "DataOps AI can't
  currently tell," at a glance, without opening the pipeline detail page.
- **Pipeline detail page:** pipeline registry fields (`GET
  /pipelines/{id}`) + recent runs (`GET .../runs?limit=20`) + freshness
  (`GET .../freshness`, full `connector_health` detail per §4.3) +
  currently-open incidents filtered by `pipeline_id`. When
  `observed_health == "unknown"`, the page leads with the "collection
  degraded" state (connector error detail, how long, last successful
  poll) rather than rendering a stale/blank freshness chart as if it were
  a normal "no data" gap.
- **Incident list / board:** `GET /incidents` filterable by
  `lifecycle_state`, suitable for a kanban-style board grouped by state
  per §5's diagram, or a flat filterable table.
- **Incident detail page:** incident core fields + `GET
  .../timeline` (chronological feed, each entry tagged by `actor`:
  `system`/`ai_agent`/`human:<id>`, rendered with distinct styling) +
  an "AI investigation" panel (`GET .../investigations`, polled while
  `status in (pending, running)`) + a "Recovery" panel showing proposed
  actions and, role-gated in the UI itself (never trust client-side
  gating alone — the API re-checks role on every call), Approve/Execute
  buttons. For `advisory_retry` actions, the panel renders the deep
  link/copyable command returned at propose time and the Execute button
  is explicitly labeled as an attestation ("I performed this manually")
  rather than implying DataOps AI will carry out the action itself — the
  UI copy must not misrepresent MVP's advisory-only boundary (§6). Once a
  recovery action reaches `recovery_validated`/`recovery_failed`, the
  panel's "Resolve" control always shows which `resolution_method` is
  about to be recorded — a one-click "Resolve" when
  `recovery_validated` (pre-filled `automated_revalidation`) vs. an
  explicit "Resolve anyway" control requiring a typed
  `resolution_reason` when attempting to resolve from
  `recovery_executing`/`recovery_failed` (`manual_override`) — so the UI
  itself makes the bypass visibly deliberate rather than a same-looking
  button in both cases (§5, §6 point 5). The `recovery_failed` variant of
  that control is additionally gated to `admin`/`recovery:execute` in the
  UI (disabled/hidden for a plain `operator` session, re-checked
  server-side regardless) and labeled distinctly, e.g. "Override failed
  validation," since it overturns a failed verdict rather than skipping
  ahead of one that hasn't run yet (qa-security-engineer rec. R13, §5).
- **Simulation lab page:** scenario picker (`GET /simulation/scenarios`)
  → start (`POST /simulation/runs`) → reuses the *exact same* incident
  detail UI/components as production incidents, with a persistent
  "SIMULATED" badge driven by `pipeline.is_simulated` on the returned
  incident — deliberately not a separate UI, so the simulation lab
  doubles as a demo/walkthrough of the real incident-response flow for
  portfolio-review purposes.
- **Realtime:** MVP is poll-based from the frontend against DataOps AI's
  own API (consistent cadence, e.g. 15–30s on incident detail, slower
  elsewhere) — no SWR/React Query dependency assumed yet (none exists in
  the portfolio repo today per `REPOSITORY_ANALYSIS.md` §3, plain
  `useEffect`/`useState` is the house style). An `GET
  /incidents/stream` Server-Sent-Events endpoint is noted as a
  stretch-goal, not MVP, so a dropped-connection gap can't mask an
  incident the way `DATA_MODEL.md` already cautions about for Supabase
  Realtime.
- **Auth from the frontend:** access token kept in memory (not
  localStorage) + httpOnly refresh cookie; the frontend never talks to
  either pipeline's Supabase project directly for DataOps-specific data
  — everything comes through this API, unlike the existing portfolio
  dashboards which query Supabase directly from the browser. (The
  existing public `/air-quality` and `/pulse` pages are unaffected and
  keep doing what they do today.)

---

## 8. Deployment considerations (brief — see note)

Kept brief; qa-security-engineer's reliability/benchmark doc and the
Team Lead's roadmap own the full cost analysis.

- **Recommended for MVP:** one small container (512MB–1GB) running
  FastAPI + in-process APScheduler jobs (`api/scheduler/jobs.py`) for the
  per-pipeline poll/reconcile/detection passes, on a low-cost host (e.g.
  a small VPS or a container platform's smallest tier) behind
  `dataops.khangdo.dev`. DataOps AI's own Postgres can be a small managed
  instance (Supabase/Neon free-or-cheapest tier is plenty at this
  volume: ~720 + ~2,880 source rows/month).
- **Why not serverless FastAPI (Lambda/Vercel functions) for MVP:**
  serverless functions don't hold a long-lived in-process scheduler —
  polling would need an external cron (e.g. a scheduled GitHub Actions
  workflow in DataOps AI's **own** repo, or a managed scheduler) hitting
  an authenticated internal trigger endpoint instead. Workable, and
  arguably cheaper at idle, but adds moving parts (a second
  cron-definition surface, cold-start latency on investigation-trigger
  calls) for a system handling two low-cadence pipelines where cost is
  already low on a tiny always-on container. Flagged as a viable
  alternative, not a rejection — revisit if actual hosting cost data
  (qa-security-engineer / team-lead) says otherwise.
- MVP's only secrets are the two connectors' read-only Supabase keys
  (recovery introduces none, per §6) — these fit comfortably in the host
  platform's standard secret/env-var store, no dedicated secrets-manager
  service needed at this scale (note for qa-security-engineer's
  SECURITY.md to
  confirm/override).

---

## 9. Open questions / assumptions (explicit)

1. **Public demo vs. private-only tool** — does `dataops.khangdo.dev`
   need a public, read-only "portfolio visitor" view (recruiters
   browsing without logging in), or is it login-walled entirely? This
   materially affects whether a `viewer` role needs to exist without
   authentication at all (e.g. a long-lived read-only demo token) versus
   every role requiring login. **Needs a human/team-lead decision** —
   assumed for this document: login-walled, with `viewer` still requiring
   auth, because an ops/incident tool exposing even read-only incident
   detail (including AI reasoning traces) publicly is a bigger surface
   than the existing public dashboards' plain metrics.
2. **Maker-checker for recovery (approve ≠ execute person) — resolved.**
   qa-security-engineer confirmed (cross-review, Phase 0) that
   same-operator approve+execute is an acceptable MVP default given
   propose/approve/execute are three separate audited calls and MVP
   recovery is advisory-only (`advisory_retry` is attestation-only,
   `force_finalize_stuck_run` never leaves DataOps AI's own DB) — the
   separate `recovery:execute` scope (§2) remains in place for a future
   maker-checker policy without an API change, but is not required to be
   enforced as two distinct identities today. Revisit if a real automated
   executor (§6 point 3's Phase 2+ option) or a backfill/replay action is
   ever added, per qa-security-engineer's own caveat.
3. **True backfill/replay is out of MVP scope** (§6, point 3) because
   neither pipeline's `workflow_dispatch` accepts a date-range input
   today, and because MVP recovery is advisory-only in the first place
   (`SYSTEM_DESIGN.md` §2/§9) — there is no automated executor for it to
   plug into yet regardless. If the project owner later wants Phase 2+
   automated recovery (§6, point 3's "Phase 2+ option"), a date-range
   backfill action would additionally need a pipeline-side workflow
   change, which is a separate, later decision outside this Phase 0
   scope.
4. **AI investigation deployment topology** — whether
   `intelligence_plane/agent/investigation_service.py` runs **in
   process** (same Python process, same deploy unit, called directly by
   `control_plane/incidents/service.py` per `SYSTEM_DESIGN.md` §6/§8) or
   as a **separate service** over HTTP is left to be resolved jointly
   with ai-engineer (message sent, §10). `SYSTEM_DESIGN.md`'s sequence
   diagram (§8) depicts a direct, synchronous-looking call, which this
   document assumes as the default for the automatic-trigger path (§4.6,
   §5) — ai-engineer's `AI_AGENT_DESIGN.md` should confirm or correct
   this, since it affects whether `api/scheduler/jobs.py` needs to treat
   investigation calls as fire-and-forget background tasks (to avoid
   blocking the scheduler loop on LLM latency) rather than a plain
   in-line function call.
5. **Exact Market Pulse RLS / credential scoping** — per
   `REPOSITORY_ANALYSIS.md`, Market Pulse's anon-key read access is
   corroborated only by the frontend's own behavior, not verified SQL.
   The connector's read-only credential assumption in §2 inherits this
   same caveat; `data_plane/collectors/market_pulse.py` must fail
   defensively (raise a `schema_drift`/connector-health incident, not
   crash silently) if an expected column is missing, per `adr/0002`
   consequence already flagged by data-engineer.
6. **Phase 2+ automated recovery credential provisioning** (two
   fine-grained GitHub PATs, `actions:write` only, one per pipeline repo)
   is explicitly **not needed for MVP** (§6) — noted here only so it
   isn't rediscovered as a surprise if/when the project owner chooses to
   pursue Phase 2+ automated execution; nothing to provision now.
7. **Canonical-model reconciliation (Phase 0.1, Item 7 fields) — resolved.**
   This revision's recovery-validation fix introduced wire-level fields
   (`recovery_action.target.affected_source_keys`,
   `recovery_action.validation_result`, and `incident_event.detail.
   {resolution_method, resolution_reason}` on the resolving event) as a
   recommendation to data-engineer; `DATA_MODEL.md` §9 (task #17) has
   since landed them verbatim — `recovery_action.affected_source_keys`
   (text[], frozen at propose time) and `recovery_action.validation_result`
   (typed enum, same values this document's §6 algorithm writes) — this
   document's naming required no changes (task #19's alignment pass).
8. **Item 5's canonical-model dependency — resolved.** §4.3's
   `connector_health` response shape (`status`, `consecutive_poll_failures`,
   `last_successful_poll_at`) and §4.5/§5's new `connector_unavailable`
   incident type and `system_detected_recovery` resolution_method were
   designed here against data-architect's `SYSTEM_DESIGN.md` §13
   architecture; the underlying `sync_state` field extensions and the new
   `incident.type`/`dedup_key` value have since landed in `DATA_MODEL.md`
   §3/§4/§5.2 (data-engineer's task #29) with the same field names.
9. **`system_detected_recovery`'s exact scope is a judgment call, not yet
   battle-tested** — this document generalizes data-architect's
   `run_stuck`/`connector_unavailable` auto-resolve examples
   (`SYSTEM_DESIGN.md` §6, §13.3) into a single resolution_method rather
   than literal system-triggered auto-resolution, specifically to avoid
   reintroducing the kind of "system resolves without a human" ambiguity
   Item 7 just removed. Flagged to data-architect for confirmation this
   still satisfies the UX intent behind their original "auto-resolve"
   language (one-click human confirm, not zero-click) — message sent,
   §10.

---

## 10. Cross-review status

`SYSTEM_DESIGN.md` and `adr/0001-architecture.md` were already **done**
by the time this document was finalized, so the following were read and
incorporated directly (not treated as open disagreements):
module/directory layout (three-plane structure, adopted verbatim in §1);
MVP recovery is advisory-only with zero additional write credential
(§6, superseding this document's earlier draft which had designed a real
GitHub Actions `workflow_dispatch` executor — revised out before sending
anything to the team, so no disagreement was ever surfaced externally);
AI investigation auto-triggers on incident detection rather than waiting
for a human/API call (§4.6, §5 — this document's lifecycle model and
rate-limit design were adjusted accordingly, including demoting
`acknowledged` from a lifecycle state to a non-blocking flag so it can't
appear to gate the automatic transition).

Still sent, as genuinely new information data-architect/ai-engineer
could not have had:
- **To data-architect:** (a) cross-review request for this document's
  full endpoint/state-machine detail against `SYSTEM_DESIGN.md`'s plane
  boundaries (task #12); (b) explicit flag that `control_plane/simulation`
  (the failure-simulation lab, task-brief-required) is a submodule this
  document adds that wasn't in `SYSTEM_DESIGN.md`'s original tree, for
  awareness/sign-off; (c) the `recovery:execute` scope split (approve vs.
  execute as distinct roles) as an elaboration of their advisory-only
  decision, for confirmation it doesn't conflict with anything already
  decided.
- **To ai-engineer:** the exact shape of §4.6 (investigation trigger
  request/response, `root_cause`/`recommended_actions` schema, including
  that `recommended_actions[].action_type` must be drawn from this
  document's narrow MVP catalog — `advisory_retry` /
  `force_finalize_stuck_run` / `acknowledge_and_monitor` — not an
  open-ended value) so `AI_AGENT_DESIGN.md`'s structured outputs match
  this contract without a later rework, plus open question #4 above
  (in-process vs. separate-service deployment topology for the agent,
  and whether the automatic-trigger call needs to be non-blocking/
  background from the scheduler's perspective).

**Addendum (post-hoc, since `AI_AGENT_DESIGN.md`/`adr/0003` were already
done when this section was written):** ai-engineer's design independently
confirms the async trigger/poll contract and the single-`incident_event`
write (its §8, open question #1), recommends the same in-process
deployment this document assumed by default (its §8, open question #2 —
resolved, not left open), and adds a `recommended_actions[i].target`
field this document has now adopted verbatim into §4.6's example above.
One rename flagged to ai-engineer — **resolved**: this document's earlier
working draft used `retry_run` as the advisory action's `action_type`;
after reconciling with `SYSTEM_DESIGN.md`'s advisory-only MVP recovery
decision (§6), it was renamed to `advisory_retry` here. ai-engineer
confirmed the rename applied cleanly to `AI_AGENT_DESIGN.md`/`adr/0003`
(no semantic conflict — their design already treated every `action_type`
as advisory/non-executing by construction) — the enum is now
byte-identical across both documents. Cross-review for Phase 0 is fully
closed as of this note.

Any reply received after this document's initial write-up will be
incorporated as a dated addendum below this line rather than a silent
rewrite, so the cross-review trail stays visible.

---

## Phase 0.1 addendum — Item 7 (Recovery Validation), 2026-12-20

Triggered by the independent architecture reviewer's conditional approval
of Phase 0 (task #33 on `docs/_team_tasklist.md`'s Phase 0.1 table).
Reviewer's finding: generic succeeded-or-partial recovery validation was
wrong in both directions (a subsequent partial/succeeded run could mask
the originally-affected source still failing, or a different source's
new failure could wrongly fail a recovery that actually worked), and an
unreconciled contradiction existed between the lifecycle diagram's
"system auto-resolve after validation window" and the transition-
authority summary's "Human-only: ... resolve."

**What changed in this revision** (§4.5, §4.7, §5, §6, §7 above — edited
in place, not a separate document):
- `recovery_action.target` gained a server-computed, propose-time-frozen
  `affected_source_keys` array, derived from the triggering run's
  unhealthy `pipeline_run_source_result` rows.
- `/validate`'s algorithm was rewritten to check only those specific
  source keys against the most recent closed run since execution — not
  the run's aggregate `normalized_status` — with distinct rules for
  incidents with no triggering run (freshness fallback) and for
  `acknowledge_and_monitor` (no automated validation at all).
- The "system auto-resolve" lifecycle edge was removed entirely;
  `resolved` is now reached only via a human `resolve` call carrying an
  explicit `resolution_method: automated_revalidation | manual_override`
  (a third value, `system_detected_recovery`, was added by the later Item 5
  addendum below, and `DATA_MODEL.md` §4's `incident_event.detail`
  convention reflects all three),
  with `manual_override` requiring a mandatory `resolution_reason` and
  going through the identical audit trail — resolving the diagram/summary
  contradiction by making both say the same thing: resolve is always
  human-triggered.
- Confirmed, not changed: this does not weaken the "mandatory human
  approval before any production-affecting action" boundary, because that
  boundary is `approve → execute` (§6 point 1), a different gate than
  `resolve`, which only closes DataOps AI's own incident record.

**Acceptance criterion (Phase 0.1 §Acceptance criteria, item 7)**:
"validation checks the specific originally-affected source's result, not
generic run status; manual-bypass path is labeled, audited, and
reconciled with the mandatory-human-approval claim (no contradiction)" —
met by the changes above; self-verified by re-reading §5's diagram
against its own transition-authority summary line by line post-edit to
confirm no remaining "system → resolved" edge exists anywhere in this
document.

**Dependency carried forward**: the new fields this fix introduces
(`affected_source_keys`, `validation_result`,
`resolution_method`/`resolution_reason`) are recommendations to
data-engineer for `DATA_MODEL.md`'s canonical `recovery_action`/
`incident_event` shapes (Phase 0.1 Item 1, task #17) — see open question
§9.7. This document's own task #19 (canonical-model alignment pass) will
reconcile against whatever data-engineer finalizes.

Sent to qa-security-engineer (task #34, validation/approval consistency
review) once this edit landed, per the Phase 0.1 task assignment.

**Update, same day**: task #34 came back **done** with two findings: R12
confirmed no contradiction between `resolve`/`manual_override` and the
approval gate (matching this addendum's own reasoning above), and R13
recommended scoping `manual_override` from `recovery_failed`
specifically to `admin`/`recovery:execute` (matching `/execute`'s own
bar), rather than uniformly at `operator`, since overriding a *failed*
verdict is materially higher-stakes than not waiting for a check that
hasn't run yet (the `recovery_executing` case, left at `operator`).
Applied throughout §4.5/§5/§6/§7 above.

---

## Phase 0.1 addendum — Item 5 (Connector Health vs. Pipeline Health), 2026-12-20

Triggered by the same architecture reviewer's Item 5 finding (task #30 on
`docs/_team_tasklist.md`'s Phase 0.1 table), building on data-architect's
already-completed `SYSTEM_DESIGN.md` §13 (task #28).

**Reviewer's finding**: the Phase 0 design conflated "no new `pipeline_run`
row observed" with "the pipeline failed to run" — if DataOps AI's own
collector can't reach a pipeline's Supabase project, that silence looked
identical, from inside the Detector, to the pipeline genuinely not
running, producing false `freshness_sla_breach` alerts during a DataOps
AI-side outage that has nothing to do with the pipeline itself.

**What changed in this revision** (§4.3, §4.5, §4.6, §5, §7 above — edited
in place):
- `GET /pipelines/{pipeline_id}/freshness` now returns a three-way
  `observed_health: healthy | failed | unknown` plus a `connector_health`
  sub-object (`status`, `consecutive_poll_failures`,
  `last_successful_poll_at`), per data-architect's join table
  (`SYSTEM_DESIGN.md` §13.1). `is_breached` is `null`, never `true`, when
  `observed_health == "unknown"` — the mechanical guard against the false
  alert.
- Documented the Detector-level suppression this depends on: while
  connector health is `error` past a 3-poll debounce, the detector
  suspends `freshness_sla_breach`/`run_failed`/`run_stuck` evaluation
  entirely for that pipeline and raises a new `connector_unavailable`
  incident type instead (same idempotent dedup-key discipline as every
  other type).
- `connector_unavailable` incidents never trigger the automatic AI
  investigation (§4.6) — there's nothing for the agent to meaningfully
  root-cause in "N consecutive poll failures against our own collector,"
  and investigating it risks the agent speculating about the pipeline
  itself from evidence that only describes DataOps AI's own blindness.
- Introduced a third `resolution_method`, `system_detected_recovery`, for
  incidents (this type and others, e.g. a self-healed `run_stuck`) that
  never had a `recovery_action` reach `executing` — still always a
  human-triggered `resolve` call (consistent with the Item 7 fix's
  invariant that no incident of any type auto-resolves without one),
  distinguished from `closed_no_action` ("never a real problem") because
  this means "a real, confirmed problem that fixed itself."
- `GET /metrics/overview` and the pipeline detail page's UI contract (§7)
  now require `observed_health: "unknown"` to render as a visually
  distinct "collection degraded" state, never folded into the same
  "failed" treatment.

**Acceptance criterion (Phase 0.1 §Acceptance criteria, item 5)**: "an
explicit unknown/unobservable state exists, distinct from healthy/failed,
consistently reflected in SYSTEM_DESIGN.md/DATA_MODEL.md/API_SPEC.md;
freshness alerts don't fire on 'no data' when the real cause is connector
failure" — met by the changes above for the API_SPEC.md side; consistency
with `SYSTEM_DESIGN.md` verified by reading §13 directly before writing
this addendum (not inferred secondhand); `DATA_MODEL.md`'s side is
now also closed — data-engineer's task #29 landed `connector_health`,
`consecutive_poll_failures`, and `last_successful_poll_at` on `sync_state`
plus the `connector_unavailable` incident type and its dedup key
(`DATA_MODEL.md` §3/§4/§5.2) — previously tracked as open question §9.8.

**Judgment call flagged back to data-architect**: generalized their
`run_stuck`/`connector_unavailable` "auto-resolve" language into
`system_detected_recovery` (still human-click-required) rather than
literal system-triggered resolution, to keep the Item 7 "no incident
auto-resolves without a human" invariant uniform across the whole
document instead of carving out a second exception that could look like
the same contradiction resurfacing. Message sent requesting confirmation
this still satisfies their intended UX (§9.9).

## Phase 1 implementation addendum (2026-12-21)

Implemented endpoints: `/auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/me` (§4.1); `/auth/me` additionally returns `recovery_execute_scope`. Operational probes `/healthz` and `/readyz` are unversioned and defined in `docs/adr/0005-phase1-foundation-decisions.md`. Refresh/logout require header `X-DataOps-CSRF: 1`; refresh-token reuse returns `401 AUTH_REFRESH_REUSED`. Frozen details: `docs/PHASE1_CONTRACT.md`. Per `SYSTEM_DESIGN.md` §16, the generated OpenAPI is authoritative if this ever disagrees.

## Phase 2 implementation addendum (2026-12-21)
Implemented (read-only, `viewer`+): `GET /pipelines`, `/pipelines/{pipeline_id}` (UUID or slug), `/pipelines/{pipeline_id}/sources`, `/runs`, `/runs/{run_id}`, `/runs/{run_id}/sources`, `/pipelines/{pipeline_id}/freshness`, `/metrics/overview`. Not implemented (deferred): all registry write endpoints (§4.2 POST/PATCH/PUT), `/metrics?window=`, `/slo`. Field names follow the database models (`declared_schedule`, `declared_schedule_interval_seconds`, `freshness_threshold_seconds`); overview omits `open_incident_count` until Phase 3. `observed_health` is `unknown` (with `is_breached: null`) when connector health is `error` after 3 consecutive failures, when no successful poll has happened, or when a poll succeeded but no run has ever been collected. Contract: `docs/PHASE2_CONTRACT.md`; OpenAPI is authoritative.

## Phase 3 implementation addendum (2026-12-21)
Implemented: `GET /incidents` (filters `pipeline_id`, `lifecycle_state`, `status`, `severity`, `type`, `open_only`; keyset cursor), `GET /incidents/{id}`, `GET /incidents/{id}/timeline` (ordered by `incident_event.seq`, opaque cursor; the path is `timeline`), `POST /incidents/{id}/comments|acknowledge|unacknowledge|resolve|close-no-action|reopen`. Deferred: `POST /incidents` (manual creation). Deviations from §4.5/§5, all in ADR 0011: the system may auto-resolve **only** `run_stuck` incidents on affirmative evidence (§5's "no system auto-resolve" is narrowed accordingly); `resolve` with `manual_override` is allowed from `detected`/`reopened` (no recovery states exist yet); `automated_revalidation` returns 409 until Phase 5; `dedup_key` is never exposed. Errors: 404 `INCIDENT_NOT_FOUND`; 409 `INCIDENT_STATE_CONFLICT`, `ALREADY_ACKNOWLEDGED`, `CONDITION_NOT_CLEARED`, `RESOLUTION_METHOD_UNAVAILABLE`; 400 `RESOLUTION_REASON_REQUIRED` and input-length codes; 422 malformed id/cursor. OpenAPI is authoritative.

## Phase 4 addendum — AI investigation (offline provider; ADR 0012, `docs/PHASE4_CONTRACT.md` §9)

Authoritative source is the generated OpenAPI; these four routes are drift-checked against `docs/schema/endpoints.json`.

| Method + path | Role | Purpose |
|---|---|---|
| `GET /api/v1/intelligence/status` | viewer | Whether the AI plane is enabled, which provider, whether a live call would currently be allowed (`live_ready`) and every unmet gate (`reasons`: `INTELLIGENCE_DISABLED`, `LIVE_DISABLED`, `NO_API_KEY`, `NO_PRICE`, `BUDGET_EXHAUSTED`, ...), configured model ids, price table date, budgets, spend and remaining. Never returns key material. |
| `POST /api/v1/incidents/{incident_id}/investigations` | operator | Operator-triggered investigation. `202` created; `200` existing active or cached result; `503 INTELLIGENCE_DISABLED`; `409` cannot run (reasons in `details`); `404 INCIDENT_NOT_FOUND`; `422` malformed. Never changes incident state. |
| `GET /api/v1/incidents/{incident_id}/investigations` | viewer | Newest first, keyset cursor. |
| `GET /api/v1/investigations/{investigation_id}` | viewer | One investigation: structured result, evidence blocks, retrieved chunks, citation validation, usage and `cost_usd` (computed from configured prices, not a billed amount), heuristic confidence (not a probability). `404 INVESTIGATION_NOT_FOUND`. |

Guarantees named, not assumed: one active investigation per incident (partial unique index), one completed result per cache key for `hypotheses`/`insufficient_evidence` outcomes (partial unique index); the external provider call itself is **not** exactly-once.
