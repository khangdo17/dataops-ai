# System Design (Phase 0 proposal)

Status: Proposed. Builds directly on `docs/REPOSITORY_ANALYSIS.md` (verified
upstream facts) and `docs/DATA_MODEL.md` (canonical metadata model, sync
strategy). This document designs DataOps AI itself: a modular-monolith
platform that observes two independently-owned, unmodified pipelines
(Air Quality, Market Pulse) and adds monitoring, incident detection,
AI-assisted investigation, and controlled recovery on top, without becoming
a runtime dependency of either.

## 1. Guiding constraints (carried forward, not re-litigated)

- **Zero new runtime coupling** into either upstream pipeline (ADR 0002,
  settled). DataOps AI is a pure, read-only, independently-failing
  consumer of two external Supabase projects.
- **Modular monolith MVP**, not microservices: one deployable FastAPI
  backend + one Next.js frontend, not a service mesh.
- **Deterministic detection before LLM-based analysis**: incidents are
  raised by rule-based logic over `pipeline_run` facts; the AI investigation
  agent explains/augments an already-detected incident, it does not decide
  whether one exists.
- **Provider-independent LLM integration**; pgvector for retrieval only
  where justified, not vector-DB-by-default.
- Avoid Kafka, Kubernetes, microservices, multiple vector DBs, and agent
  frameworks unless a clear justification is documented (§5).

## 2. Three-plane architecture

DataOps AI is organized into three planes with one-directional dependency
flow: **Intelligence → Control → Data**. Each plane is a set of Python
modules inside the single FastAPI codebase (modular monolith), not a
separately deployed service — the planes are a *logical* boundary enforced
by module structure and import rules, not a network boundary.

```mermaid
flowchart TB
    subgraph EXT["External systems (read-only, unmodified)"]
        AQ[("Air Quality Supabase\nair_quality_pipeline_runs")]
        MP[("Market Pulse Supabase\npipeline_runs")]
    end

    subgraph DP["Data Plane"]
        COL["Collectors\n(per-pipeline connectors)"]
        NORM["Normalizer\n(raw -> canonical pipeline_run)"]
        STORE[("DataOps AI Postgres\n(pipeline, pipeline_run,\nsource_result, sync_state)")]
    end

    subgraph CP["Control Plane"]
        REG["Pipeline Registry\n(static config: cadence, timeout,\nconnector type)"]
        DET["Deterministic Detector\n(rules over pipeline_run)"]
        LIFE["Incident Lifecycle\n(state machine, see §6)"]
        ORCH["Recovery Orchestrator\n(controlled, human-gated actions)"]
    end

    subgraph IP["Intelligence Plane"]
        RAG["Retrieval\n(pgvector over incident history\n+ run context)"]
        AGENT["Investigation Agent\n(LLM, provider-independent)"]
    end

    subgraph API["API + UI"]
        FASTAPI["FastAPI app\n(REST, auth, orchestration)"]
        NEXT["Next.js frontend\n(dashboard, incident view)"]
    end

    AQ -- "poll (SELECT, read-only)" --> COL
    MP -- "poll (SELECT, read-only)" --> COL
    COL --> NORM --> STORE
    STORE --> DET
    REG --> COL
    REG --> DET
    DET --> LIFE
    LIFE -- "incident opened" --> RAG
    RAG --> AGENT
    AGENT -- "root-cause draft,\nsuggested actions" --> LIFE
    LIFE --> ORCH
    ORCH -. "human-approved only,\nnever auto-executed on\nupstream pipelines" .-> AQ
    ORCH -. "human-approved only" .-> MP
    STORE <---> FASTAPI
    LIFE <---> FASTAPI
    AGENT <---> FASTAPI
    FASTAPI <--> NEXT
```

Note on the Recovery Orchestrator's dotted arrows to the upstream
pipelines: see §7. For the MVP, "recovery" against either pipeline is
**advisory/manual** (e.g., "re-run this GitHub Actions workflow" surfaced
as a copyable command or a link to the Actions UI) rather than an
automated API call DataOps AI makes on the pipelines' behalf — this keeps
the zero-new-runtime-coupling constraint intact even for the recovery path
and avoids giving DataOps AI write credentials it does not need for the
MVP. Automated recovery (e.g., DataOps AI calling the GitHub Actions
`workflow_dispatch` API) is flagged as a Phase 2+ option, not built now.

## 3. Component responsibility table

| Component | Plane | Responsibility | Does NOT do |
|---|---|---|---|
| **Collectors** (`collectors/air_quality.py`, `collectors/market_pulse.py`) | Data | Poll each pipeline's Supabase REST/Postgres endpoint on its own schedule; read `sync_state.open_run_watch_list` before polling to know which in-flight runs to re-query by key; isolate failures per-pipeline (one connector's outage never blocks the other) | Write to upstream Supabase; interpret/normalize status; detect incidents; decide on its own whether a watched run has reached a terminal state (see note below — that is Normalizer's output, not a raw-status check) |
| **Normalizer** (`collectors/normalize.py`) | Data | Map each pipeline's raw row shape to the canonical `pipeline_run` / `pipeline_run_source_result` model; compute `content_hash`; preserve unknown columns in `source_payload`; determine `normalized_status`, which is what actually decides whether a watched run has reached a terminal state (e.g. Air Quality's raw `'partial_success'` only becomes terminal once mapped to `normalized_status = partial`) | Decide severity; call the LLM; poll upstream itself |
| **Metadata Store** | Data | DataOps AI's own Postgres: canonical tables from `DATA_MODEL.md`, `sync_state`, idempotent upserts | Store upstream pipelines' business data (`crypto_prices` etc.) — explicit non-goal, carried from `DATA_MODEL.md` |
| **Pipeline Registry** | Control | Static, versioned config: which pipelines exist, their declared cadence/timeout, which connector class to use, credential reference (not the credential itself) | Store secrets in code; perform polling itself |
| **Deterministic Detector** | Control | Rule evaluation over new/changed `pipeline_run` rows and over the registry's expected-cadence data (freshness/absence detection): `run_failed`, `run_stuck`, `run_partial_streak`, `freshness_sla_breach`, `schema_drift` (see `DATA_MODEL.md` `incident.type`); idempotent incident creation keyed on `(pipeline_id, type, dedup_key)` (`DATA_MODEL.md` §5 — `dedup_key` is never null, replacing the earlier, broken `triggering_pipeline_run_id`-keyed constraint) | Call the LLM; decide how to *fix* anything |
| **Incident Lifecycle** | Control | Own the incident state machine (§6 boundary; full detail is backend-engineer's `API_SPEC.md`); sequences when the Intelligence Plane is invoked (on `open`, not before); records `incident_event` timeline entries | Implement detection rules (reads their output); implement AI reasoning |
| **Recovery Orchestrator** | Control | Hold a small, explicit catalog of recovery *actions* (MVP: advisory/manual only, §2, §7); gate any future automated action behind human approval + audit log | Auto-execute against upstream pipelines in the MVP; invent actions outside its catalog |
| **Retrieval (RAG)** | Intelligence | pgvector similarity search over past incidents + their resolutions + relevant run context, to ground the investigation agent in this project's own history | Be a general-purpose document store; replace deterministic detection |
| **Investigation Agent** | Intelligence | Given an opened incident, assemble context (triggering run(s), recent history, similar past incidents via RAG), call a provider-independent LLM interface to draft a root-cause hypothesis and suggested next action; write results back as `incident.ai_root_cause` + `incident_event` entries | Open/close incidents itself; take any action against a pipeline; run unsupervised in a loop (ai-engineer's `AI_AGENT_DESIGN.md` owns the detailed agent design — this doc only fixes the plane boundary and the "deterministic-first" contract) |
| **FastAPI app** | API | REST endpoints, auth/authz, request orchestration across planes, scheduling triggers for collectors/detector (via APScheduler or equivalent in-process scheduler, not a separate service) | Contain business rules inline — those live in the plane modules it calls |
| **Next.js frontend** | API/UI | Dashboard (pipeline health, incident list/detail, timeline), mirrors the portfolio repo's proven per-feature-hook + graceful-degradation convention (`REPOSITORY_ANALYSIS.md` §3) | Talk to upstream Supabase projects directly — always goes through DataOps AI's own FastAPI backend |

## 4. Module boundaries (modular monolith)

Single FastAPI codebase, enforced by directory + import-linter-style rules
(exact lint tool is backend-engineer's call in `API_SPEC.md`/CI setup):

```
dataops_ai/
  data_plane/
    collectors/        # one module per upstream pipeline; implements a shared Connector protocol
    normalize/
    models/             # SQLAlchemy models for pipeline, pipeline_run, source_result, sync_state
    repository/         # data-access layer; only this layer issues SQL
  control_plane/
    registry/           # pipeline config, loaded from DB + static config, not hardcoded per-pipeline logic
    detection/           # rule engine, one rule module per incident type
    incidents/           # lifecycle/state machine, incident_event audit trail
    recovery/            # action catalog, MVP = advisory only
    simulation/           # Failure Simulation Lab; see the §12.1 import exception below
  intelligence_plane/
    retrieval/           # pgvector queries, embedding generation
    agent/                # LLM client abstraction (provider-independent), prompt templates, investigation orchestration
  api/
    routers/              # FastAPI routers, one per bounded resource (pipelines, runs, incidents, investigations)
    auth/
    scheduler/            # in-process cron-equivalent (APScheduler) triggering collectors + detector
  frontend/ (separate Next.js app, own package.json, consumes api/ only via HTTP)
```

**Note on the watch-list feedback edge**: updating `sync_state.open_run_watch_list` (removing a run once it reaches a terminal state) depends on *normalized* status, not raw status — only the Normalizer's output can say a watched run is actually done. This is a small feedback edge from Normalizer back to `sync_state`, not a purely Collector-internal concern; it is mediated by the shared `repository/` data-access layer (both Collector and Normalizer write through it), so neither module needs a direct dependency on the other for this (confirmed with data-engineer during cross-review, see §11).

**Import rule**: `data_plane` must not import from `control_plane` or
`intelligence_plane`. `control_plane` may import from `data_plane` (reads
canonical models) but not from `intelligence_plane`. `intelligence_plane`
may import from both (it needs run context and incident state) but nothing
may import *from* `intelligence_plane` except `api/`. This keeps the
dependency arrow one-directional (Intelligence → Control → Data) and means
the Intelligence Plane could be deleted or disabled entirely (e.g., no LLM
API key configured) without breaking detection or monitoring — a concrete,
testable fault-isolation property *within* DataOps AI itself, mirroring
the fault isolation DataOps AI provides *for* the two upstream pipelines
(§7).

**Exception, added in Phase 0.1 security review (#27):** the general rule
above ("`control_plane` may import from `data_plane`") has one deliberate
carve-out: `control_plane/simulation/` must **not** import from
`data_plane/collectors` specifically (it may still import from
`data_plane/repository`/`models` like any other Control Plane module,
since it writes synthetic rows directly through the repository layer).
This is the CI-enforced half of simulation isolation's "cannot reach real
credentials" guarantee — see §12.1 for the full mechanism and rationale.
Flagged during review because this file's general import-rule text didn't
previously cross-reference the exception specified only in §12.1.

## 5. Trade-offs considered

### 5.1 Modular monolith vs. microservices
**Chosen: modular monolith.** A portfolio-scale project monitoring two
pipelines does not have the independent-scaling, independent-deployment,
or team-ownership pressures that justify microservices' operational cost
(service discovery, distributed tracing, network-boundary error handling,
multiple CI/CD pipelines). A modular monolith gets the *design* benefit
(enforced module boundaries, clear plane separation) without the
*operational* cost (Kubernetes, inter-service auth, partial-failure
handling at the network layer). Rejected microservices explicitly because
this project's actual failure/scaling profile (low request volume, two
upstream sources polled every 5–15 minutes, no team split) does not need
it — introducing it here would be solving a problem the project doesn't
have, at the cost of demonstrating unnecessary complexity rather than
engineering judgment.

### 5.2 Polling vs. event-driven ingestion
Already decided in ADR 0002 (pull-based polling + reconciliation, Realtime
as supplementary only) — not re-litigated here. This document adopts it
as given; see ADR 0002 for the full alternatives analysis (webhooks, log
shipping, Realtime-only).

### 5.3 Single PostgreSQL vs. ClickHouse for metrics/time-series
**Chosen: single PostgreSQL (or dedicated Supabase Postgres project) for
the MVP; ClickHouse deliberately deferred, not adopted.** Reasoning:
- Actual row volume is small: Air Quality ~720 runs/month, Market Pulse
  ~2,880 runs/month (`REPOSITORY_ANALYSIS.md` summary table) — on the
  order of 3,600 rows/month combined, trivial for Postgres even over
  years of retention. ClickHouse's value proposition (columnar storage,
  sub-second aggregation over billions of rows) does not apply at this
  scale.
- `pgvector` (for RAG, §2) runs inside Postgres — a second database
  (ClickHouse) for metrics plus Postgres for everything else would mean
  two storage systems, two backup/migration stories, and cross-database
  joins to correlate an incident (Postgres) with its metric trend
  (ClickHouse) for no volume-driven benefit at this scale.
- Postgres window functions / `generate_series` are sufficient for the
  freshness/staleness and trend queries the Control Plane needs
  (e.g., "rows per hour over the last 7 days").
- **Where this could flip**: if a later phase adds high-cardinality,
  high-frequency raw metrics (e.g., per-request latency sampling at
  sub-second granularity across many more pipelines), that would revisit
  this trade-off. Noted as a documented non-goal for the MVP, not a
  permanent rejection.

### 5.4 Dedicated Supabase project vs. self-hosted Postgres (Docker Compose)
**Chosen: PostgreSQL via Docker Compose for local dev; a dedicated Supabase
project (or equivalent managed Postgres) for any deployed environment —
decision deferred to deployment time, not hardcoded into the app.**
DataOps AI's own backend talks to its own database through a plain
SQLAlchemy/`asyncpg` connection string, not the Supabase client SDK,
specifically so the same code runs against local Docker Postgres in dev
and a managed Postgres (Supabase or otherwise) in any hosted environment,
without a code branch for "local" vs. "prod" storage. This is independent
from — and must not be confused with — the two *external*, read-only
Supabase projects (Air Quality, Market Pulse) that DataOps AI only ever
queries via their REST/PostgREST APIs (§2, ADR 0002); DataOps AI's own
storage is a separate concern with full read/write control.

### 5.5 pgvector vs. a dedicated vector database
**Chosen: pgvector, inside the same Postgres instance, only for the
Intelligence Plane's retrieval need (similar-past-incident search).**
Rejected a dedicated vector DB (Pinecone, Weaviate, etc.): at MVP scale
(incident volume is bounded by how often two small pipelines actually
fail — expected to be low, certainly not millions of vectors), a separate
vector database adds an operational dependency, a second credential to
manage, and a second system to keep in sync with the relational incident
data it is supposed to be retrieving context *for* — correctness is
easier to reason about when the vector column lives in the same
transaction as the row it describes. Revisit only if retrieval corpus
size or query latency requirements outgrow pgvector's HNSW/IVFFlat index
performance, which is far beyond this project's expected scale.

### 5.6 Agent framework vs. direct LLM calls
**Leaning: direct, provider-independent LLM client calls with an explicit,
code-defined investigation sequence (assemble context → retrieve similar
incidents → prompt → parse structured output → write back), not a general
agent framework (LangChain/LlamaIndex/AutoGPT-style).** Rationale: the
investigation flow is a small, fixed number of steps with a well-defined
input (one incident + its run context) and output (a structured root-cause
hypothesis + suggested action), not an open-ended multi-tool agent loop —
a bespoke, testable function is simpler to reason about, cheaper to run,
and easier to keep provider-independent (swap the LLM client, not a
framework's provider abstraction) than adopting a framework whose
abstractions this use case doesn't need. **This is ai-engineer's call to
finalize in `AI_AGENT_DESIGN.md`/ADR 0003** — flagged here as the
data-architect's recommendation and the plane-boundary contract (§2, §3)
it must respect (deterministic-first, LLM invoked only after an incident
already exists), not a constraint on the agent's internal implementation
choice.

### 5.7 In-process scheduler vs. a separate worker/queue system
**Chosen: in-process scheduler (e.g., APScheduler) running inside the
FastAPI app process for collectors + detection, not a separate task-queue
system (Celery + Redis/RabbitMQ).** At this project's call volume (a
handful of scheduled polls per hour, plus on-demand LLM investigation
calls that are not latency-critical in the sub-second sense), a dedicated
broker is infrastructure the workload doesn't justify. Trade-off accepted:
an in-process scheduler means a restart briefly pauses scheduled jobs and
ties scheduling availability to the API process's availability — judged
acceptable because a missed poll cycle is exactly what the reconciliation
pass (`DATA_MODEL.md` §Reconciliation) is designed to self-heal, and
because the detection cadence (minutes) tolerates a few minutes of restart
downtime. If investigation calls later need to be long-running/retryable
independent of the API process, introducing a lightweight queue (not
necessarily Celery) is a Phase 2+ option, not built now.

## 6. Incident lifecycle — module boundary (detail owned by backend-engineer)

The Control Plane's Incident Lifecycle module owns a state machine with,
at minimum, the states implied by `DATA_MODEL.md`'s `incident.status`
enum: **open → investigating → resolved**, plus **acknowledged** as an
intermediate human-triage state before or alongside `investigating`. This
document fixes only the module's external boundary, not its full
transition table:

- **Inputs** the Incident Lifecycle module accepts: a new incident request
  from the Deterministic Detector (carries `type`, `severity`, `dedup_key`
  — always present, computed per `DATA_MODEL.md` §5.2 — and
  `triggering_pipeline_run_id`, which is only a UI/display reference and
  is null for freshness/absence/drift incidents); human actions from the
  API layer (`acknowledge`, `resolve`, `comment`);
  a result callback from the Intelligence Plane (`ai_root_cause` draft,
  logged as an `incident_event`).
- **Outputs**: `incident_event` timeline rows (audit trail, `DATA_MODEL.md`
  §`incident_event`); a trigger to the Intelligence Plane gated to the
  incident's transition into `investigating` (not on every poll) — under
  normal operation this fires once per incident, but this is an
  **at-least-once-with-dedup** guarantee, not exactly-once: §14 defines
  the bounded-retry/orphan-handling behavior if a process restart
  interrupts an in-flight investigation call, which can cause a second
  attempt for the same incident; the investigation table's one-row-per-attempt
  record (keyed per incident) is what keeps that safe to retry, not a
  scheduler-level exactly-once promise; a trigger
  to the Recovery Orchestrator only on explicit human request, never
  automatically.
- **Idempotency contract** (carried from `DATA_MODEL.md` §5, not
  redefined here): incident creation is keyed on `(pipeline_id, type,
  dedup_key)`, `dedup_key` never null — the Lifecycle module, not the
  Detector, owns enforcing this uniqueness (e.g., via a DB constraint +
  upsert-or-ignore) and the uniform reopen-vs-new rule (`DATA_MODEL.md`
  §5.3: no matching row → new; matching non-terminal row → no-op;
  matching terminal row → reopen), so a detection pass that reruns after
  a crash/retry cannot duplicate an open incident and a recurring episode
  reopens its original record instead of fragmenting into a new one.
- Full transition table, who may trigger which transition, and the
  self-healing/resolution pattern (e.g., "a stuck run that later
  completes successfully") are backend-engineer's detailed design in
  `API_SPEC.md` — not duplicated here. **Correction from earlier Phase 0
  wording**: self-healing never literally auto-resolves an incident with
  no human step — per `API_SPEC.md`'s `system_detected_recovery`
  resolution method (task #30), the system detects and pre-fills the
  resolution, but a human still clicks `/resolve`, exactly the same
  human-final-click principle already required for recovery-driven
  resolution (§6/Item 7). This keeps one consistent rule for the whole
  lifecycle: the system may open an incident and may propose/pre-fill any
  transition, but only a human closes one out — never a silent, zero-click
  system resolution, even for a condition the system itself detects as
  cleared.

## 7. Fault isolation from the two upstream pipelines

This is a hard requirement, not best-effort: **if DataOps AI is down, Air
Quality and Market Pulse must keep running completely unaffected**, and
conversely a failure in either pipeline must degrade DataOps AI gracefully
rather than crash it.

| Failure scenario | Effect on upstream pipeline | Effect on DataOps AI | Why |
|---|---|---|---|
| DataOps AI backend process crashes/is down | **None.** Pipelines run on their own GitHub Actions cron, independent of DataOps AI's existence | Collectors stop polling; next successful poll + reconciliation pass (`DATA_MODEL.md` §Reconciliation) catches up on restart | DataOps AI only ever issues outbound `SELECT`s; it holds no credential the pipelines' own run path calls, triggers, or waits on (ADR 0002) |
| DataOps AI's own Postgres is down | **None** | Collectors' writes fail; collector catches the error, logs it, retries next cycle; no partial upstream read is lost since source rows are untouched by a failed local write | Upstream state lives in the pipelines' own Supabase projects, not derived from DataOps AI's store |
| One upstream Supabase project is down/unreachable | **N/A (that is the pipeline's own availability, unrelated to DataOps AI)** | Only that pipeline's collector fails; the other pipeline's collector is a fully independent connector instance/task and is unaffected (§3, §4 — Collectors are per-pipeline, isolated) — DataOps AI raises a distinct `connector_unavailable` incident for the affected pipeline and **suspends** (does not evaluate) freshness/absence detection for it while unhealthy, rather than misreporting "pipeline failed" — see §13, this supersedes this row's earlier wording which conflated "can't observe it" with a freshness breach | Two independent connectors, two independent credentials, two independent try/except boundaries — no shared client/session between pipelines |
| LLM provider outage / rate limit / missing API key | **None** (Intelligence Plane never touches upstream pipelines directly) | Incidents still open/track via deterministic detection (§5.6, §2 one-directional dependency: Control Plane does not depend on Intelligence Plane succeeding); `ai_root_cause` stays null, surfaced in the UI as "investigation pending/unavailable" rather than blocking incident visibility | Deterministic-detection-first design decouples "an incident exists" from "the AI explained it" |
| A pipeline's schema drifts (esp. Market Pulse, no SQL source of truth per `REPOSITORY_ANALYSIS.md` §2) | **None** | Normalizer's defensive parsing catches missing/renamed columns, preserves what it can in `source_payload`, and raises a `schema_drift` incident rather than crashing the collector loop | Collectors never assume a column exists without a defensive check; see `DATA_MODEL.md` non-goals |
| Recovery Orchestrator misconfigured / buggy | Bounded to **advisory output only** in the MVP (§2) — there is no automated write path into either pipeline to malfunction against | DataOps AI itself may show an incorrect suggested action, correctable like any other UI bug | MVP scope deliberately excludes automated write access to upstream pipelines, eliminating this as a blast-radius concern until a future phase explicitly designs it (with its own approval/audit ADR) |

**Credential boundary, concretely**: DataOps AI holds exactly two
read-only external credentials (one per upstream Supabase project, scoped
to the run-metadata table per ADR 0002/`REPOSITORY_ANALYSIS.md` open
question #4) plus full read/write control of its *own* Postgres — it never
holds a `service_role` key for either upstream project, and the MVP has
no recovery action that writes to either upstream project at all.

## 8. Sequence diagram — scheduled collector run → incident detected → AI investigation triggered

```mermaid
sequenceDiagram
    participant Sched as In-process Scheduler
    participant Col as Collector (per pipeline)
    participant Norm as Normalizer
    participant Store as DataOps AI Postgres
    participant Det as Deterministic Detector
    participant Life as Incident Lifecycle
    participant Agent as Investigation Agent
    participant RAG as pgvector Retrieval
    participant LLM as LLM Provider

    Sched->>Col: trigger poll (per pipeline cadence)
    Col->>Col: query upstream Supabase\n(append-only sweep + open-run watch list)
    Col-->>Store: (on upstream failure) nothing written;\nlog + retry next cycle
    Col->>Norm: raw row(s)
    Norm->>Norm: map to canonical pipeline_run,\ncompute content_hash
    Norm->>Store: upsert pipeline_run /\npipeline_run_source_result
    Sched->>Det: trigger detection pass
    Det->>Store: read new/changed pipeline_run rows\n+ registry cadence/timeout config
    Det->>Det: evaluate rules\n(run_failed / run_stuck / freshness_sla_breach / ...)
    alt rule fires, no existing open incident for this key
        Det->>Life: create incident (type, severity,\ndedup_key, triggering_pipeline_run_id)
        Life->>Store: insert incident + incident_event(detected)
        Life->>Agent: invoke investigation\n(incident transitions to investigating)
        Agent->>Store: load incident + triggering run(s)\n+ recent pipeline_run history
        Agent->>RAG: retrieve similar past incidents (pgvector)
        RAG-->>Agent: top-k similar incidents + resolutions
        Agent->>LLM: prompt (context + retrieved examples)
        LLM-->>Agent: structured root-cause hypothesis\n+ suggested action
        Agent->>Life: write back ai_root_cause +\nincident_event(hypothesis)
    else rule does not fire, or incident already open (non-terminal row for this dedup_key)
        Det->>Store: no-op (idempotent on\n(pipeline_id, type, dedup_key), DATA_MODEL.md §5)
    end
    Life-->>Store: incident_event(s) recorded (audit trail)
```

## 9. Rejected alternatives (summary)

| Alternative | Rejected because |
|---|---|
| Microservices (separate collector/detector/agent services) | No independent-scaling or team-ownership pressure at this project's scale (§5.1); adds network-boundary failure handling and deployment surface the modular monolith's module boundaries already address at the code level |
| Kafka / event streaming between planes | No volume (§5.3) or multi-consumer fan-out need; an in-process function call / DB row is sufficient between planes that live in one process |
| Kubernetes | Docker Compose is sufficient for a single-backend, single-frontend, single-DB deployment; no multi-node scheduling need |
| Dedicated vector DB | pgvector is sufficient at expected incident volume (§5.5) |
| Celery/Redis task queue | In-process scheduler sufficient at this call volume (§5.7); revisit only if investigation calls need independent long-running retry |
| General agent framework (LangChain-style) for investigation | Fixed, small step sequence; a bespoke provider-independent client is simpler and equally capable (§5.6) — ai-engineer's call to finalize |
| ClickHouse for run-metadata metrics | Volume (~3,600 rows/month combined) doesn't approach the scale where columnar storage pays off (§5.3) |
| Automated recovery actions against upstream pipelines (MVP) | No write credential is needed/held in the MVP; keeps the zero-new-runtime-coupling constraint airtight even on the recovery path (§2, §7) |

## 10. Open questions needing a human decision (carried forward / added)

Carried from `REPOSITORY_ANALYSIS.md` (not re-solved here, restated for
visibility in the architecture doc):
1. Exact live schema + RLS policies of Market Pulse's four tables —
   unverifiable from the repo; affects how defensively the Market Pulse
   collector/normalizer must be written (already designed defensively,
   §7, but cannot be schema-validated against real production columns
   without access).
2. Whether Air Quality has/needs a stuck-run cleanup job upstream, or
   whether DataOps AI's own `stuck` normalization (`DATA_MODEL.md`) is
   the *only* place this gets handled — a product decision about whether
   DataOps AI should ever suggest/offer a cleanup action upstream (out of
   MVP scope per §2/§7, but worth the project owner's explicit sign-off).
3. What credentials DataOps AI will actually be granted per Supabase
   project (anon key reuse vs. a newly provisioned scoped read-only
   role) — operational dependency on the project owner, blocks final
   connector implementation detail (not the architecture itself).

New, raised by this document:
4. **Authentication model for DataOps AI itself** — the portfolio repo
   has no auth pattern to reuse (`REPOSITORY_ANALYSIS.md` §3); as an
   internal ops tool, DataOps AI likely needs at least a single
   shared-operator login (not public, unlike the portfolio dashboards).
   This architecture assumes *some* auth exists at the API layer (§3,
   FastAPI "auth/authz") but does not pick a mechanism — that is
   explicitly backend-engineer's/qa-security-engineer's call
   (`API_SPEC.md`, `SECURITY.md`), flagged here only so it isn't missed
   as "someone else's problem" by both sides.
5. **Hosting target for the deployed environment** (not just local Docker
   Compose) — a dedicated Supabase project, a different managed Postgres,
   or self-hosted — is left open in §5.4 by design; the project owner's
   budget/preference (cost efficiency is an explicit goal) should decide,
   not an implementation detail buried in code.

## 11. Cross-review records

### 11.1 data-architect <-> data-engineer (task #14)

Cross-reviewed against `REPOSITORY_ANALYSIS.md`/`DATA_MODEL.md` (task #14
on the shared tasklist). No inconsistencies found; data-engineer confirmed
the following design choices made in this document and supplied one
clarification, now folded into §3/§4 above:

- The `repository/` data-access layer is intentionally the sole issuer of
  SQL against the canonical tables (not scattered ORM access near
  collectors) — this is what lets the `(pipeline_id, external_run_key)`
  upsert idempotency contract be enforced in one place.
- Collectors and Normalizer are correctly split into separate modules;
  `DATA_MODEL.md` described the sync mechanics as one continuous *flow*,
  not one continuous *step* — no transactional coupling requires them to
  be merged. Clarification: the watch-list's terminal-state check depends
  on Normalizer's `normalized_status` output, not raw status — folded
  into §3/§4 above.
- Incident-idempotency enforcement (then keyed on `(pipeline_id, type,
  triggering_pipeline_run_id)`; **superseded by `DATA_MODEL.md` §5's
  `(pipeline_id, type, dedup_key)` design** — `triggering_pipeline_run_id`
  is null for exactly the incident types this key needed to cover,
  which is why it was replaced, §5.1) belongs to the Incident Lifecycle
  module, not the Detector — confirmed: the Detector should stay a stateless,
  side-effect-free rule evaluator that can safely rerun every poll cycle,
  with persist-or-no-op idempotency enforced only at the point of
  creation in Lifecycle.
- Restricting the MVP Recovery Orchestrator to advisory-only output (no
  automated write path into either upstream pipeline) is confirmed as the
  more rigorous reading of ADR 0002's "zero new runtime dependency"
  constraint, extended from the read/ingestion path (which ADR 0002
  explicitly analyzed) to the recovery/write path (which it did not) — a
  write-capable action (e.g. a GitHub Actions `workflow_dispatch` call)
  would introduce a new credential and a new failure mode (DataOps AI
  causing a pipeline run, not just observing one) and, per data-engineer,
  would warrant its own future ADR with a fresh blast-radius analysis and
  human-approval gate design, not a silent extension of ADR 0002's
  read-only rationale.

### 11.2 data-architect <-> backend-engineer (task #12)

Cross-reviewed `API_SPEC.md`'s full endpoint/state-machine detail against
this document's plane boundaries. **No conflicts found; both items
backend-engineer flagged for sign-off are approved as consistent, and the
cross-review surfaced two more additions worth recording here for future
readers of this document alone.**

- **`control_plane/simulation/` (failure-simulation lab) — approved.**
  Not in this document's original module tree (§4), but it fits the
  Control Plane cleanly: it only orchestrates synthetic incidents through
  the same Incident Lifecycle and Recovery Orchestrator machinery used for
  real ones (per `API_SPEC.md` §4.8/§8, it always routes to
  `mock_action.py` for any pipeline flagged `is_simulated`), it never
  touches an upstream pipeline's actual Supabase project, and it imports
  nothing from `intelligence_plane`. It does not need its own plane — it
  is a Control Plane concern by the same test §3/§4 already apply to
  `registry`/`detection`/`incidents`/`recovery`. The hard invariant
  `API_SPEC.md` §4.8 adds (any real executor must itself refuse to run
  against `is_simulated=true`, as defense in depth, not just a UI
  convention) is a good strengthening of this document's own
  fault-isolation posture (§7) and is endorsed without change.
- **`recovery:execute` as a scope distinct from the `operator`/`admin`
  role split — approved.** This document deliberately left DataOps AI's
  own auth mechanism as an open question (§10 item 4) rather than
  constraining it; a maker-checker-capable scope is an elaboration within
  that open space, not a conflict with anything fixed here. It is
  consistent with §7's credential-boundary principle (least privilege,
  gate sensitive actions narrowly) applied to internal authz rather than
  external credentials.
- **Two further Control Plane submodules not in this document's original
  tree — `observability/` (execution history & metrics) and
  `data_quality/` (configured checks over run-metadata)** — also reviewed
  and approved on the same basis as `simulation/`: both only read
  `data_plane`'s canonical tables (via their own `repository.py`, which is
  a different concern from `data_plane/repository`'s role as sole SQL
  issuer *for the canonical tables* — each plane may still have its own
  repository layer over its *own* tables, e.g. `incidents`,
  `recovery_actions`, which this document did not previously make
  explicit and is worth stating outright: the "one repository per
  table-owning module" pattern, not "one repository for the whole
  codebase"), neither imports from `intelligence_plane`, and
  `data_quality`'s explicit non-goal (metadata-level checks only, no
  validation of the pipelines' actual data tables) matches `DATA_MODEL.md`
  non-goals verbatim.
- No disagreement with `API_SPEC.md`'s detailed incident lifecycle state
  machine (§5 there) — it is a superset of this document's sketch (§6)
  exactly as intended: the automatic investigation trigger gated to the
  `detected → investigating` transition (fires once under normal
  operation; see §14 for the corrected at-least-once-with-dedup framing,
  not a hard exactly-once guarantee) and the non-blocking `acknowledged` flag
  (rather than a blocking state) both match this document's wording
  verbatim, and recovery approve/execute remaining strictly human-gated
  matches §7's fault-isolation posture for the recovery path.
- One naming note, not a conflict: `API_SPEC.md` renamed its advisory
  action's `action_type` from an earlier `retry_run` to `advisory_retry`
  after reconciling with this document's advisory-only decision (§2);
  `ai-engineer`'s `AI_AGENT_DESIGN.md` still references the old name in
  places — flagged by backend-engineer to ai-engineer directly as a
  one-line sync, not something this document needs to resolve.

---

# Phase 0.1 Remediation

The sections below (§12–§15) were added in response to an independent
architecture reviewer's conditional approval of Phase 0 (see
`docs/_team_tasklist.md` "Phase 0.1"). They extend, and in one place
(§7's connector-unavailable row, corrected above) revise, the Phase 0
design above rather than replacing it. Cross-referenced tasks: #26
(simulation execution boundary), #28 (connector vs. pipeline health),
#35 (scheduler ownership), #39 (public demo architecture boundary, input
to `docs/adr/0004-public-demo-isolation.md`).

## 12. Simulation isolation — execution-boundary architecture (Item 4 / task #26)

Reviewer's concern: a conventional `is_simulated` flag checked by
application code at the point of use is not a **structural** guarantee —
a missed check, a copy-pasted code path, or a future contributor adding a
new action type without remembering the check could let a simulated
incident reach a real credential or a real recovery effect. This section
fixes the execution-boundary design so the simulation path is prevented
from reaching real credentials/recovery **by the shape of the code and
the schema**, not by a runtime `if` statement someone has to remember to
write correctly. data-engineer owns the physical data-model half (task
#25, e.g. the exact `is_simulated` column placement and any FK/CHECK
constraints) — this section specifies what the execution-boundary design
*requires* of that physical model so the two reconcile; see the
coordination note at the end of this section.

### 12.1 No shared import path to real credentials

`control_plane/simulation/` (§4's module tree) **does not import**
`data_plane/collectors/` at all — not `base.py`, not
`air_quality.py`/`market_pulse.py`. This is the module that holds every
reference to a real Supabase client and every real credential lookup
(`api/core/config.py`'s secret-reference resolution, per §7's credential
boundary). A simulation scenario never needs a collector in the first
place: instead of polling anything, `control_plane/simulation/service.py`
**writes synthetic `pipeline_run` / `pipeline_run_source_result` rows
directly**, through `data_plane/repository` (the same sole-SQL-issuer
layer real collectors write through, §4/§11.1) but with a fabricated
in-memory payload it constructs itself from the scenario definition
(`stuck_run`, `partial_failure_streak`, `schema_drift`,
`freshness_sla_breach`) — never a network call to either upstream
Supabase project.

This is enforced the same way the plane-boundary import rule already is
(§4): an import-linter contract forbidding
`control_plane.simulation -> data_plane.collectors` is added alongside
the existing `intelligence_plane`/`control_plane`/`data_plane` contracts,
checked in CI. The guarantee this gives is stronger than a runtime flag
check: **there is no code path inside the simulation module that could
even construct a real `Connector` instance**, let alone call it — a bug
in the simulation module's logic cannot reach a credential it never
imported, regardless of what condition does or doesn't fire correctly.

**Runtime backstop under the CI gate (added per qa-security-engineer's
preliminary #27 review):** a CI-enforced lint rule is an
enforcement-pipeline guarantee, not a pure code-shape one — it depends on
CI actually running and gating correctly, and a future *indirect* path
(dependency injection, a shared service locator, `importlib`, a factory
both planes register into) would not be caught by a direct-import linter
rule at all. To close that gap the same way §12.3's schema `CHECK`
constraint already backstops the API-layer credential restriction, the
**single factory function that constructs a real `Connector`** —
`get_connector(pipeline)`, the lowest common chokepoint every real-data
code path must go through to obtain one, not something each call site
reimplements — re-reads `pipeline.is_simulated` from the DB and **raises**
rather than returning a connector if it is true. This is deliberately
centralized at the one factory function rather than duplicated as a check
in every caller: it automatically covers not just recovery dispatch
(§12.2) but any present or future code path that might otherwise try to
poll a simulated pipeline's "real" source — including §12.5 below, which
names a concrete gap this closes.

### 12.2 Recovery dispatch: branch before lookup, not guard after

`control_plane/recovery/service.py`'s action dispatch does not call a
real action handler and then check `is_simulated` as a guard inside it
(a pattern where a missed or incorrectly-ordered check could leak
through). Instead, the dispatch function branches on `pipeline.is_simulated`
**before** any reference to the real handler map is evaluated:

```
if pipeline.is_simulated:
    handler = mock_action.handle            # the only function ever called
else:
    handler = ACTION_HANDLERS[action_type]   # advisory_action / force_finalize_action
handler(action, pipeline, params)
```

Two structural properties make this stronger than a single `if`,
specifically so a future contributor cannot accidentally regress it:
1. `mock_action.py` **does not import** `advisory_action.py` or
   `force_finalize_action.py` (the real handlers) — so even if the
   branch above were deleted or miswired, the simulated code path
   physically cannot call into real-handler code, because it never
   imported the module that contains it (same technique as §12.1).
2. `ACTION_HANDLERS` (the real dispatch map) is never constructed or
   indexed at all when `pipeline.is_simulated` is true — the real
   handlers are not merely "not called," they are never looked up,
   so there is no intermediate state (e.g., a resolved-but-unexecuted
   reference to `force_finalize_action.handle`) that a later code change
   could accidentally invoke.

This invariant is re-checked in `control_plane/recovery/service.py`
immediately before every `execute` call (not only at propose time), per
`API_SPEC.md` §4.8 — a simulated pipeline's `is_simulated` flag is
re-read from the DB at execute time, not cached from an earlier request,
so a (hypothetical, not currently possible) later migration of a
pipeline's flag cannot leave a stale in-flight action pointed at the
wrong handler.

### 12.3 Structural data isolation this execution boundary requires

The execution boundary above only holds if the physical data model makes
two things true (requirement **to** data-engineer's #25, not a
redefinition of it):
1. A pipeline row's `is_simulated = true` must be **incompatible at the
   schema level** with holding a real connector credential reference.
   **Closed by data-engineer's #25, stronger than the nullable-ref CHECK
   sketched here originally** (`DATA_MODEL.md` §3 `pipeline_connector_credential`
   / §7.3): the credential lives in its own table with a composite FK to
   `pipeline(id, is_simulated)` plus `CHECK (pipeline_is_simulated =
   false)`, so a simulated pipeline cannot have a credential *row* at all
   (not merely a null field on one) — even if application code forgot to
   enforce it at the API layer (§2's registry endpoints already only let
   `admin` set a credential reference; this is the DB-level backstop
   under that).
2. `is_simulated` must propagate to **every** row type the reviewer named
   — pipeline, incident, `incident_event`, investigation, recovery_action,
   and any metrics/aggregate rows — so a dashboard or metrics query can
   always filter it out by a single consistent column/derivation, not by
   re-deriving "is this fake" differently per table. Where a child row
   (e.g. `incident`) doesn't carry its own `is_simulated` column, it must
   be derivable with a single join to `pipeline` (never ambiguous, never
   requiring the consumer to special-case it).

### 12.5 Generalizing beyond recovery dispatch: `/validate` and any future real-connector call site

**Gap found by qa-security-engineer's preliminary #27 review, now closed
here:** §12.2's branch-before-lookup discipline was scoped to recovery
*dispatch* (propose/execute). `API_SPEC.md` §6 point 5's `/validate`
algorithm — "poll the pipeline's connector… for runs with `started_at`
after the action's `executed_at`" — is a **separate code path** that does
not go through `control_plane/recovery/service.py`'s dispatch map at all,
so §12.2's guarantee did not obviously cover it. Resolution, combining
both options qa-security-engineer raised:

1. **Explicit branch, matching §12.2's pattern** (requirement to
   backend-engineer, owner of `/validate`'s algorithm in `API_SPEC.md`
   §6): `/validate` must check `pipeline.is_simulated` **before**
   attempting any connector poll, exactly like §12.2's dispatch — for a
   simulated pipeline, it reads the synthetic
   `pipeline_run_source_result` rows the simulation module already wrote
   directly (§12.1), never calling `get_connector()` or attempting a live
   poll at all. This keeps simulated recovery actions *functionally*
   validatable (not just safely erroring), consistent with the public
   demo (§15) needing to render a complete propose→approve→execute→validate
   narrative for simulated incidents.
2. **`get_connector()` backstop (§12.1 addition above) as defense in
   depth**: if a future code path — `/validate` or anything else — ever
   omits the explicit branch in (1), calling `get_connector()` for a
   simulated pipeline raises rather than silently returning (or
   attempting to construct) a real client. This converts a missed check
   into a loud, caught failure instead of a real external call, so the
   "provably cannot reach real credentials" bar holds even if a specific
   call site's own `is_simulated` branch is incomplete or omitted by a
   future change.

This generalizes to a standing rule for the whole codebase, not just
these two call sites: **any code that would otherwise need a real
pipeline's connector must branch on `is_simulated` first** (§12.2's
pattern), and `get_connector()` itself is the backstop for any call site
that doesn't. `/validate` is the one concrete instance found so far;
backend-engineer should audit `API_SPEC.md`/the implementation plan for
any other place that polls "the pipeline's connector" without routing
through this rule.

### 12.6 Summary: structural barriers, not one check

| Barrier | Where | Defeats |
|---|---|---|
| No import of `data_plane/collectors` from `control_plane/simulation` | Code structure, CI-enforced | Simulation code ever holding/using a real credential object |
| `get_connector()` raises for `is_simulated=true` (re-read from DB) | Single factory chokepoint, runtime | Any call site — known or future — that omits its own explicit `is_simulated` branch and tries to obtain a real connector for a simulated pipeline |
| Branch-before-lookup + `mock_action` importing nothing from real handlers | `control_plane/recovery/service.py` dispatch | A simulated incident's recovery action ever executing a real effect |
| Explicit `is_simulated` branch before any connector poll | `control_plane/recovery/service.py` `/validate` algorithm (requirement to backend-engineer) | Validation of a simulated recovery action ever attempting a live upstream poll |
| `is_simulated` schema-level incompatible with a credential reference + propagated to every row type | `data_plane`/`control_plane` schema | A simulated pipeline/incident/action ever being mistaken for (or silently promoted to) real, in data or in a query |

Coordination: sent to data-engineer (requirement 12.3), backend-engineer
(requirement 12.5, the `/validate` branch), and qa-security-engineer (full
§12 for task #27's security review, including the runtime-backstop and
`/validate` fixes made in response to their preliminary pass) — see the
SendMessage log; this section will be revised again if any of the three
raises a further conflict or finds another gap.

## 13. Connector health vs. pipeline health (Item 5 / task #28)

Reviewer's concern: the Phase 0 Detector design (§3, §7) conflated "no
new `pipeline_run` row observed" with "the pipeline failed to run." These
are different facts with different causes, and collapsing them produces
false alerts: if DataOps AI's own collector cannot reach a pipeline's
Supabase project (network issue, credential rotation, RLS change,
Supabase outage), that silence looks identical, from inside the Detector,
to the pipeline genuinely not having run — but the correct response is
completely different ("DataOps AI can't see" vs. "the pipeline is
broken").

### 13.1 Three-way state, not two

Every pipeline has an **observed health** state that is the join of two
independent signals, not a single boolean:

| Connector health (can DataOps AI reach the source?) | Pipeline signal (what the source's data says) | Observed health | Meaning |
|---|---|---|---|
| `ok` | recent run present, terminal status healthy | `healthy` | Everything normal |
| `ok` | recent run present, terminal status failed/stuck/partial-streak, or no run within SLA window | `failed` (or the specific incident type) | A real pipeline problem — DataOps AI's own view of the source is trustworthy |
| `error` (connector itself cannot read the source right now) | **irrelevant — cannot be evaluated** | `unknown` | DataOps AI cannot currently tell whether the pipeline is fine or not; this must never be displayed or alerted as `failed` |

`unknown` is a first-class state, not an absence of a state: the
dashboard and any alerting must render/alert on it distinctly from both
`healthy` and `failed` (reviewer's acceptance criterion #5 — "explicit
unknown/unobservable state… consistently reflected"). A pipeline sitting
in `unknown` for longer than its own SLA is itself worth surfacing (as a
`connector_unavailable` incident, §13.3) — but that incident's meaning is
"DataOps AI is blind here," never "the pipeline is broken."

### 13.2 Connector health signal, concretely

Connector health is tracked per pipeline in `sync_state` via a dedicated
`connector_health` enum field (`ok`\|`error`, data-engineer's #29,
`DATA_MODEL.md` §3) — kept distinct from the pre-existing
`last_poll_status`/`last_poll_error` fields, which describe a single
poll's own content/outcome, not connector reachability. A poll attempt's
connector health is `ok` only if the
collector successfully completed a request/response cycle against the
upstream endpoint (even if the *content* then indicates a pipeline
failure) — a timeout, connection error, auth error (401/403), or
malformed/unparseable response at the transport or auth layer is `error`,
distinct from a well-formed response whose *data* says `status='failed'`
(that is a pipeline signal, not a connector signal). Two additional
fields this architecture requires of the canonical model: `consecutive_poll_failures`
(int) and `last_successful_poll_at` (timestamptz) — needed to decide (a)
how long a pipeline has been in `unknown` and (b) whether to raise
`connector_unavailable` yet (a single transient failure should not
immediately flip the whole pipeline to `unknown`-and-alerting; see §13.3's
threshold).

### 13.3 Detector behavior change

The Deterministic Detector's freshness/absence rule (§3, §8) gains a
precondition it did not have in the Phase 0 design: **before** evaluating
"has this pipeline produced a run within its SLA window," it first checks
connector health for that pipeline.

- If connector health is `ok` (as of a check within the current
  evaluation window): proceed with freshness/absence/failure rules exactly
  as designed in Phase 0 (§3, §8) — nothing changes here.
- If connector health is `error` and `consecutive_poll_failures` exceeds a
  small threshold (e.g. 3 consecutive failed polls, to avoid flapping on a
  single transient blip): **suspend** freshness/absence/run-failure
  evaluation for that pipeline entirely (do not raise `freshness_sla_breach`,
  `run_failed`, or `run_stuck` — there is no trustworthy signal to raise
  them from) and instead raise (idempotently, same dedup-key discipline as
  every other incident type, keyed on `(pipeline_id, type='connector_unavailable')`
  with no `triggering_pipeline_run_id`) a `connector_unavailable` incident.
  This is a new `incident.type` value — requirement to data-engineer
  (task #29) alongside the `unknown` state field itself.
- When connector health returns to `ok` (a poll succeeds again): the
  existing reconciliation pass (`DATA_MODEL.md` §Reconciliation) runs
  immediately rather than waiting for its normal periodic schedule, to
  close any gap accumulated during the outage before resuming normal
  freshness evaluation; the `connector_unavailable` incident becomes
  eligible for `system_detected_recovery` (same pre-filled,
  human-confirms-the-click pattern as `run_stuck`, §6) once a successful
  poll + reconciliation pass completes without finding the pipeline itself
  also broken — the system detects and pre-fills the resolution, a human
  still clicks `/resolve`, never a zero-click auto-close.

### 13.4 Why this is a Detector/architecture change, not just a UI label

It would be insufficient to leave the Detector's logic unchanged and only
relabel `failed` as `unknown` in the UI when the connector is down — the
Detector itself must **stop evaluating** the rules that would otherwise
fire a false `freshness_sla_breach`/`run_failed` incident during a
connector outage, because incidents (not just UI labels) drive the
Intelligence Plane investigation trigger (§6, §8): an AI investigation
spent explaining why a pipeline "failed" when the real cause is "DataOps
AI's own collector lost connectivity" would be a wasted (and misleading)
LLM call, not merely a cosmetic issue.

Coordination: sent to data-engineer (task #29, the `unknown` state +
`connector_unavailable` incident type + the two new `sync_state` fields)
and backend-engineer (task #30, wiring this suppression logic and the
three-way state into API_SPEC.md's freshness endpoint and alerting) — see
SendMessage log.

## 14. Scheduler ownership and execution semantics (Item 8, scheduler half / task #35)

Reviewer's concern: Phase 0 (§5.7) named "an in-process scheduler" as the
mechanism but did not say who owns the lock/schedule, what happens on
restart, what prevents overlapping polls of the same pipeline, or
implicitly assumed stronger guarantees than the design actually provides
(the "exactly once" phrasing corrected in §6/§11.2 above was exactly this
gap). This section makes all of that explicit.

### 14.1 Named owner

**The Scheduler** is the single `APScheduler` instance constructed in
`api/scheduler/jobs.py` at application startup, living inside the one
FastAPI process (`api/main.py`'s app factory). For MVP, this document
imposes a **deployment constraint**, not merely an assumption: exactly one
backend process/container is run at a time (no horizontal replica scaling
of the API service). This is what makes "the Scheduler" a true singleton
without needing a distributed lock — singleton-by-deployment-topology, not
singleton-by-coordination-protocol. If a future phase needs multiple API
replicas (e.g., for request-handling throughput), the Scheduler's jobs
must move behind a Postgres advisory lock keyed per job (`pg_try_advisory_lock`
on a hash of `(pipeline_id, job_type)`) so only one replica's scheduler
actually executes a given tick — **not built now for replicas**, named here so it is
not rediscovered as a surprise if replica count ever changes from one. *(Phase 1.1 note: a per-job advisory lock now exists in `jobs/runner.py` to arbitrate between scheduler triggers — see §17 / ADR 0007 — but replicas remain unsupported and untested.)*

### 14.2 Job types and overlap prevention

The Scheduler registers three categories of job, each independently
configured:
1. **Per-pipeline poll jobs** (one per pipeline, interval from
   `pipeline.declared_schedule_interval_seconds`'s fraction, §2 of
   `DATA_MODEL.md`) — collector fetch + normalize + upsert.
2. **Per-pipeline freshness/absence detection tick** (§13.3, and the
   periodic freshness check data-engineer's cross-review on task #14
   confirmed the Detector needs — see §11.1) — independent of whether a
   poll found anything new.
3. **Reconciliation pass** (`DATA_MODEL.md` §Reconciliation) — daily, or
   immediately on connector-health recovery (§13.3).

Every per-pipeline job (categories 1–2) is registered with
**`max_instances=1`** (APScheduler's built-in per-job concurrency cap) and
**`coalesce=True`**. Concretely: if pipeline X's poll job is still running
when its next scheduled tick fires (a slow upstream response, a GC pause,
etc.), APScheduler does not start a second concurrent execution of that
same job — the overlapping trigger is coalesced into a no-op, and the next
real execution happens at the following scheduled tick. This is what
prevents two concurrent pollers for the same pipeline from racing each
other's `sync_state` updates; it is a single-process, in-library
guarantee (not a DB lock) and is sufficient exactly because of §14.1's
single-instance deployment constraint — it would **not** be sufficient
across multiple replicas, which is why §14.1 flags the advisory-lock
upgrade path explicitly rather than silently relying on `max_instances=1`
scaling to a world it doesn't cover.

### 14.3 Restart behavior

| Interrupted state at restart | What happens | Why no manual "resume" is needed |
|---|---|---|
| Poll job was mid-fetch, nothing written yet | Next scheduled tick (within one normal interval) re-polls from `sync_state`'s last-committed cursor | Collectors only write after a successful fetch+normalize; there is no partial write to roll back or resume |
| Poll job had written some but not all rows of a batch before crashing | Next poll re-fetches the same upstream window and re-upserts | Writes are idempotent upserts keyed on `(pipeline_id, external_run_key)` (`DATA_MODEL.md` §Dedup keys) — re-processing an already-written row is a no-op, so partial progress is never lost or duplicated |
| A run was mid-watch in `sync_state.open_run_watch_list` (air_quality mutable rows) | Watch list is DB-backed (not in-memory), so it rehydrates unchanged when the Scheduler restarts and resumes watching the same keys | Watch-list state was never only in the crashed process's memory |
| An investigation call (Intelligence Plane) was in flight | The `investigation` row's status stays `pending`/`running` in the DB, never silently lost; a **startup reconciliation hook** (registered at Scheduler startup, before the first poll job fires) scans for `investigation.status IN ('pending','running')` rows older than a timeout (e.g. 2× the expected LLM call duration from `AI_AGENT_DESIGN.md`) and marks them `failed` with `error='orphaned_by_restart'`, so the incident timeline shows a concrete, terminal outcome instead of an investigation stuck forever in a non-terminal state; a human (or the existing manual re-trigger endpoint, `API_SPEC.md` §4.6) can then re-run it | Without this hook, an orphaned `running` row would never surface to a human or get retried — this closes exactly the "pending investigations" restart case the review item named |

### 14.4 LLM calls never block scheduled polling

Per ai-engineer's confirmed in-process deployment (`API_SPEC.md` §10
addendum), the Investigation Agent runs in the same process as the
Scheduler. This document requires that an investigation call be dispatched
as a **separate async task/job**, not an inline call inside a poll or
detection job's execution path — concretely, the Incident Lifecycle's
"invoke investigation on `detected → investigating`" (§6) submits the
call to its own executor (APScheduler supports per-job executors; this
document specifies a distinct executor pool for investigation jobs, sized
independently of the poll/detection job pool) so a slow or hung LLM call
cannot delay or starve a scheduled collector poll that happens to be due
at the same moment. ai-engineer's rate/concurrency/cost limits (task #36)
apply within this pool, not to it — this document only fixes that the
pool is separate, not its sizing/limits, which are ai-engineer's call.

### 14.5 No unsupported exactly-once claim

Restated plainly, correcting the Phase 0 wording fixed in §6/§11.2 above:
polling, detection, and investigation-triggering are each **at-least-once
per effective interval**, not exactly-once. Safety under retries/restarts
comes from idempotent upserts (`pipeline_run`), idempotent incident
creation (`(pipeline_id, type, dedup_key)` unique constraint, `dedup_key`
never null, §6/`DATA_MODEL.md` §5), and the orphan-handling hook above
(§14.3) — not from any
scheduler-level exactly-once guarantee, which this architecture does not
provide and does not claim.

Coordination: sent to ai-engineer (confirming the separate-executor-pool
requirement doesn't conflict with their rate/concurrency design, task #36)
— see SendMessage log.

## 15. Public demo vs. private operator center — architecture boundary (Product Refinement / task #39, input to ADR 0004)

Reviewer's concern (Product Refinement item): a public, unauthenticated
recruiter-facing demo and a private, authenticated operator tool must
coexist without the public path ever reaching real operational data or
making a live LLM call — while still being "the same project," not two
separately built-and-maintained systems. This section is **architecture
input to qa-security-engineer's `docs/adr/0004-public-demo-isolation.md`**
(task #37) — it does not itself decide policy (e.g. exact rate limits,
retention of demo sessions), only the structural boundary the ADR can rely
on.

### 15.1 Key design move: the public demo *is* the simulation lab, read-only, unauthenticated

Rather than building a second isolation mechanism for "public demo data"
alongside the one already built for "simulation data" (§12), this
document reuses §12's structural guarantees directly: **the public demo
only ever reads `is_simulated=true` rows** — the exact same rows, same
tables, same isolation barriers (§12.6) already designed for the
internal failure-simulation lab. A visitor touring the public demo is, at
the data layer, looking at a curated subset of simulation-lab scenarios,
not a parallel "fake data" system that would need its own separate
credential/recovery-isolation proof. This directly reduces task #37's ADR
to "describe one isolation mechanism and its two consumers (internal
simulation lab, public demo)" rather than two mechanisms to independently
verify.

### 15.2 Structurally separate, smaller public router

`api/routers/` gains a distinct, unauthenticated router group — e.g.
`api/routers/public_demo.py`, mounted at `/api/v1/demo/*` — that is
**not** the authenticated routers with a role check bolted on. It is a
narrower module that:
- Exposes only an explicit allow-list of read endpoints scoped to
  `is_simulated=true` data: pipeline list/detail, incident list/detail,
  incident timeline, investigation result retrieval, recovery-action
  list/detail (read-only).
- **Does not import** `data_plane/collectors` (no path to real
  credentials, same technique as §12.1) or `control_plane/recovery`'s
  execute path (no path to triggering even a `mock_action` effect from
  anonymous traffic, let alone a real one) or
  `intelligence_plane/agent/investigation_service.py`'s live-call entry
  point (§15.3) — it only reads already-stored rows via
  `data_plane/repository`/the relevant plane's own repository, filtered
  to `is_simulated=true` at the query level, not via an app-layer "oh and
  also check this flag" condition bolted onto the authenticated routers.
- Requires no `Authorization` header at all; there is no code path by
  which an anonymous demo request could be issued a `viewer`/`operator`/
  `admin` JWT, so even if a demo-router handler were buggy, it has no
  mechanism available to escalate to an authenticated action — distinct
  from "a public role with very few permissions," which would still share
  code with the authenticated path.

This mirrors §12's "branch before lookup, don't rely on a guard inside
the real path" principle one layer up: the public demo is kept out of
reach of real data/recovery/LLM calls by **what the demo router is able
to import and call at all**, not by a permission check inside the shared
routers that a public request would otherwise also hit.

### 15.3 No live LLM calls from public traffic

The public demo never triggers `POST .../investigations` (that endpoint
is simply absent from `public_demo.py`'s route table, §15.2) — it only
serves `GET .../investigations/{id}`, reading an investigation result
that was generated **once, offline, by an authenticated operator**
running the normal simulation-lab flow (§12) and then left in place as a
standing fixture for the demo scenarios. This satisfies "no unrestricted
LLM calls" structurally (anonymous traffic has no route that calls the
LLM at all) rather than via a rate limit that could be exhausted or
misconfigured. ai-engineer's task #38 (recorded/deterministic
investigation mode) specifies how that fixture content is generated and
kept deterministic/presentable — this section only fixes that the public
router cannot reach the live-call path regardless.

### 15.4 Recovery actions in the demo stay inert for two independent reasons

A demo visitor can see a proposed/approved/executed recovery action
rendered (useful for the narrative — "here's what the system recommends
and how a human would approve it"), but it can never have a real effect,
for two independent reasons that do not rely on each other:
1. **No auth path** (§15.2) — there is no way for anonymous demo traffic
   to be issued the `operator`/`admin recovery:execute` role needed to
   call `approve`/`execute` in the first place; the demo router doesn't
   even expose those write endpoints.
2. **Even if it did**, the target pipeline is `is_simulated=true`, so
   §12.2's dispatch would resolve to `mock_action` regardless of
   `action_type` — the same guarantee the internal simulation lab relies
   on.
This "two independent barriers, not one" pattern matches §12.6's summary
table and is deliberate: either barrier alone would already prevent a
real effect, so a flaw in one does not create an actual security gap, only
a defense-in-depth regression to flag.

### 15.5 What stays unchanged underneath both experiences

Per the reviewer's explicit requirement, both access experiences share:
**one modular monolith** (no second deployed service for "demo mode" —
`public_demo.py` is one more router in the same `api/` module, §4),
**read-only integration** with the real upstream pipelines (the public
path never touches either upstream Supabase project at all — it never
even reaches `data_plane/collectors`, §15.2 — so this is stricter than
"read-only," it's "no path," for the public side), **deterministic
detection first** (simulated incidents still flow through the real
Detector/Lifecycle state machine when the operator generates demo
fixtures via the normal simulation-lab flow, §12 — the demo is a view
onto real architecture behavior, not a mocked-up UI skin), and
**advisory-only recovery** (true for both real and simulated pipelines
already, §2/§7, and doubly inert for the public path per §15.4).

Coordination: this architecture boundary sent to qa-security-engineer as
input to `docs/adr/0004-public-demo-isolation.md` (task #37) — qa-security-engineer
makes the final call on policy details (rate limiting, session/analytics
handling, retention) as primary writer of that ADR; this section is not
itself the ADR.

## 16. Design specifications vs. executable sources of truth

Added pre-Phase-1, at the project owner's explicit request, to close a
gap this document shared with every other Phase 0/0.1 doc: a design
doc and the code that eventually implements it can drift, silently,
once Phase 1 starts writing code. This section states, once, which
artifact is authoritative once both exist — so no future session has
to guess or re-litigate it per-PR.

### 16.1 The rule

**A design doc (`DATA_MODEL.md`, `API_SPEC.md`) describes intent and is
authoritative until code exists. Once Phase 1 code exists, the
*executable* artifact is authoritative for structure, and the design
doc must be kept in sync with it — never the reverse.** Concretely:

- **Database schema**: Alembic migrations under (Phase 1, to be
  created) `data_plane/migrations/` are the executable source of truth
  for table/column/constraint structure. `DATA_MODEL.md` is the design
  rationale (*why* a column/constraint exists, the invariant it
  enforces) — it does not itself define the schema once migrations
  exist, and a migration that silently diverges from it is the bug,
  not the doc.
- **API contract**: the Pydantic/FastAPI request/response models and
  route declarations (Phase 1, to be created under `api/`) are the
  executable source of truth for the runtime contract; FastAPI's
  generated OpenAPI schema is this contract's canonical machine-
  readable form. `API_SPEC.md` is the design rationale (*why* a field,
  state, or status code exists) — same rule: the doc explains, the
  code and its generated schema define.
- This is a design-time rule, not yet an enforced one — there is no
  Phase 0/0.1 code to enforce it against. Phase 1 is where it becomes
  real (§16.2).

### 16.2 Drift-detection mechanism (a Phase 1 task, specified here)

A CI job, to be added in Phase 1 alongside the first migrations and
route definitions, not before:

1. **Schema drift check**: introspect the applied Alembic migration
   state (table names, columns, constraint names/types) and diff it
   against a small machine-readable extract of `DATA_MODEL.md`'s
   entity list (e.g. a front-matter YAML block per entity naming its
   table, required columns, and constraints — mechanism TBD in Phase
   1, not designed further here). CI fails on an unexplained
   mismatch in either direction (migration has a column the doc
   doesn't document, or vice versa).
2. **Contract drift check**: export FastAPI's generated OpenAPI JSON
   in CI and diff its path/field set against `API_SPEC.md`'s
   documented endpoint table. Same fail-on-mismatch rule.
3. Both checks are advisory-lint, not test-suite members — a doc
   update and a code update land in the same PR; the check exists so
   a reviewer doesn't have to manually notice when they didn't.

This mechanism is a Phase 1 deliverable (ROADMAP.md Phase 1's CI-skeleton
task should reference it), not implemented now — no code exists yet to
introspect.

## 17. Phase 1.1 deployment and scheduler addendum (2026-12-21)

Design decisions (this section and ADR 0006–0008) versus runtime sources of truth (§16: migrations, OpenAPI, `docker-compose.yml`, workflows, `SCHEDULER_MODE` code) are kept separate: if they disagree, the executable artifact wins and the document is the bug.
- **§14 amended, not repealed.** The scheduler is still a single owner and MVP is still single-process. What changed: ownership is one of `local` (in-process APScheduler) or `external` (GitHub Actions invoking the job CLI), selected by `SCHEDULER_MODE` and enforced at startup, in the CLI, and by a per-job Postgres advisory lock (ADR 0007). The in-process scheduler is only a true singleton in `local` mode.
- **Free-cloud topology** (ADR 0006): Vercel Hobby → Render Free (Docker, sleeps) → Neon Free. The API may be asleep; scheduled work must not depend on it.
- **Module placement:** `dataops_ai/jobs/` (registry, runner, CLI wiring) and `api/scheduler/` sit above the three planes; planes must not import them (static rule R8).
- **Phase 2 (implemented):** collectors are importable only from `jobs/` (and tests); `control_plane/simulation` still cannot import them; `jobs/collection.py` runs both pipelines in one execution under per-pipeline advisory locks plus the job-level lock; connector health lives in `sync_state` and is surfaced three-way by `/freshness` (ADR 0009).
- **Sleeping backend vs. §13 connector health:** an unobserved window (job delayed/dropped, backend asleep) is `unknown`, never `failed`.
