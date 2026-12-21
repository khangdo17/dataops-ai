# ADR 0001: Overall System Architecture — Modular Monolith with Three-Plane Separation

## Status

Proposed

## Context

DataOps AI is a portfolio project demonstrating Data Platform Engineering,
Data Observability/Reliability, System Design, AI Engineering/RAG, and
Agentic Workflows for a Data Engineer with a Python/SQL/PySpark/Azure/
Airflow/dbt/PostgreSQL/ClickHouse background. It centralizes monitoring,
data-quality/incident detection, AI-assisted root-cause investigation, and
controlled recovery for two existing, independently-owned pipelines (Air
Quality Monitoring Platform, Vietnam Market Pulse — see
`docs/REPOSITORY_ANALYSIS.md`), via read-only metadata polling with **zero
new runtime coupling** into either pipeline (settled in
`docs/adr/0002-metadata-integration.md`).

Key facts from repository analysis that shape this decision:
- Both pipelines are small-scale (combined ~3,600 run-metadata rows/month),
  independently deployed via GitHub Actions, each with its own Supabase
  Postgres project, and genuinely different schemas (one SQL-verified and
  richer, one inferred from code and thinner — `REPOSITORY_ANALYSIS.md`).
- Neither pipeline has any existing event/webhook mechanism, and adding
  one is explicitly out of scope (hard constraint, ADR 0002).
- The portfolio frontend that already displays both pipelines'
  run-metadata read-only has no authentication anywhere — no existing
  pattern to extend for an internal ops tool (`REPOSITORY_ANALYSIS.md`
  §3).
- The project owner's initial architecture direction: independent repo,
  modular monolith for MVP, Python/FastAPI backend, PostgreSQL or a
  dedicated Supabase project, Next.js/TypeScript frontend, Docker Compose
  local dev, GitHub Actions CI/CD, deterministic detection before
  LLM-based analysis, pgvector where justified, provider-independent LLM
  integration — with an explicit instruction to avoid Kafka, Kubernetes,
  microservices, multiple vector DBs, or agent frameworks unless clearly
  justified, and to prefer simplicity, maintainability, reliability, and
  cost efficiency.

This ADR records the overall architecture decision implementing that
direction, having evaluated it against the verified facts above rather
than accepting it as unquestionable. The detailed design (diagrams,
component table, module boundaries, failure-mode analysis, rejected
alternatives) lives in `docs/SYSTEM_DESIGN.md`; this ADR records the
decision and its rationale at the level ADRs are meant to operate at.

## Decision

DataOps AI will be built as a **modular monolith**: a single deployable
Python/FastAPI backend plus a single Next.js/TypeScript frontend, backed
by one PostgreSQL database (Docker Compose locally; a dedicated managed
Postgres — Supabase or equivalent — for any deployed environment),
internally organized into three logically separated, one-directionally
dependent planes:

1. **Data Plane** — per-pipeline collectors (pull-based polling against
   each upstream Supabase project's REST/Postgres endpoint, read-only),
   a normalizer mapping each pipeline's native schema into one canonical
   model, and DataOps AI's own metadata store.
2. **Control Plane** — a pipeline registry, a deterministic (rule-based)
   incident detector that runs strictly before any LLM involvement, an
   incident lifecycle/state machine, and a recovery-action catalog that is
   advisory-only in the MVP (no automated write access to either upstream
   pipeline).
3. **Intelligence Plane** — pgvector-backed retrieval over past incidents
   and a provider-independent LLM client that drafts root-cause hypotheses
   for *already-detected* incidents; it can be disabled entirely (no LLM
   key configured) without breaking detection or monitoring.

The dependency direction is fixed as Intelligence → Control → Data, and is
enforced at the module/import level within one codebase, not via separate
network-deployed services. See `docs/SYSTEM_DESIGN.md` §2–§4 for the
diagrams and module-boundary detail, and §6 for how the Incident
Lifecycle's boundary interfaces with backend-engineer's detailed state
machine in `API_SPEC.md`.

Deployment: Docker Compose for local dev (backend, frontend, Postgres as
services); GitHub Actions for CI/CD (lint, Pytest, Playwright/equivalent
E2E, build); hosting target for any deployed environment is left as an
operational choice (§5.4, `SYSTEM_DESIGN.md`), not hardcoded into the
application.

## Alternatives considered

### A. Modular monolith (chosen)
Single deployable backend with enforced internal module boundaries between
the three planes. **Pros:** matches the project's actual scale (two
pipelines, low request/poll volume), avoids distributed-systems failure
modes (partial deployment, network partition between planes, service
discovery) that this project has no organic pressure to need; the plane
separation still gives a reviewer-visible architecture story and a real
testable property (Intelligence Plane can be removed without breaking
Control/Data). **Cons:** scaling the three planes independently (e.g., if
the Intelligence Plane's LLM calls became the bottleneck) would require a
later extraction; accepted as a non-issue at MVP scale and explicitly
revisitable rather than designed around prematurely.

### B. Microservices (one service per plane, or per component)
Rejected for the MVP. At ~3,600 combined run-metadata rows/month and two
upstream sources polled every 5–15 minutes, there is no scaling,
deployment-cadence, or team-ownership pressure that microservices solve —
only cost: service discovery, inter-service auth, distributed tracing,
multiple CI/CD pipelines, and partial-failure handling at the network
layer where an in-process function call would do. Introducing it here
would demonstrate unnecessary operational complexity rather than
engineering judgment, which runs counter to the project's own stated goal
of showing production-grade, appropriately-scoped engineering.

### C. Single generic "sync service" instead of per-pipeline collectors
Considered and rejected at the collector level specifically (not the whole
architecture): the two pipelines' schemas differ enough (mutable vs.
insert-only rows, presence/absence of a `run_id` correlator, structured
vs. unstructured error detail — `REPOSITORY_ANALYSIS.md` comparison table)
that one generic poller would either hide that difference behind leaky
abstraction or grow pipeline-specific branches inside a "generic" module
anyway. Per-pipeline collector classes implementing a shared `Connector`
protocol is more implementation surface but models the real difference
honestly, consistent with `DATA_MODEL.md`'s decision not to pad Market
Pulse's thinner schema to match Air Quality's.

### D. Event-driven plane communication (message bus between Data/Control/Intelligence)
Rejected for the MVP. With all three planes in one process, a message bus
(even an in-process one like an event emitter, let alone Kafka) adds
indirection without a corresponding benefit — the planes communicate via
direct function calls and shared Postgres state, and the one-directional
import rule (§ above, detail in `SYSTEM_DESIGN.md` §4) gives equivalent
decoupling at compile/lint time. Kafka specifically is rejected outright:
no multi-consumer fan-out or durable-stream-replay requirement exists at
this volume.

### E. ClickHouse (or another columnar store) for run-metadata/metrics, alongside Postgres
Rejected for the MVP despite being named as an available skill in the
target role. Combined run volume (~3,600 rows/month) does not approach
the scale where columnar storage's benefits (sub-second aggregation over
billions of rows) materialize; it would add a second storage system, a
second backup/migration story, and cross-database joins to correlate an
incident with its metric trend, for no volume-driven benefit. `pgvector`
already lives inside the same Postgres instance used for everything else,
reinforcing single-store simplicity. Explicitly left as a documented,
revisitable non-goal — not a permanent architectural rejection — if a
later phase adds genuinely high-cardinality, high-frequency metrics.
Full reasoning in `SYSTEM_DESIGN.md` §5.3.

### F. Dedicated vector database (Pinecone/Weaviate/etc.) for RAG
Rejected for the MVP. Expected incident volume is bounded by how often two
small pipelines actually fail — far below the scale where a dedicated
vector DB's indexing performance matters — and keeping the vector column
in the same Postgres transaction as the incident row it describes is
simpler to reason about than synchronizing two systems. Full reasoning in
`SYSTEM_DESIGN.md` §5.5.

### G. Agent framework (LangChain/LlamaIndex/AutoGPT-style) for the investigation agent
Leaning against, pending ai-engineer's final call in `AI_AGENT_DESIGN.md`/
ADR 0003: the investigation flow is a small, fixed sequence (assemble
context → retrieve similar incidents → prompt → parse structured output →
write back), not an open-ended multi-tool agent loop, so a bespoke,
provider-independent client is simpler, cheaper, and easier to keep
testable than adopting a general framework's abstractions for a
narrower-than-framework use case. This ADR fixes only the surrounding
constraint (deterministic detection must happen first, and the
Intelligence Plane must be optional/disable-able) — not the Intelligence
Plane's internal implementation, which is ai-engineer's decision to make
and justify in its own ADR.

### H. Celery + broker (Redis/RabbitMQ) for scheduling/background work
Rejected for the MVP in favor of an in-process scheduler (e.g.,
APScheduler) running inside the FastAPI process. At this call volume (a
handful of scheduled polls per hour, non-latency-critical investigation
calls), a dedicated broker is infrastructure the workload doesn't justify.
Accepted trade-off: a process restart briefly pauses scheduled jobs,
mitigated by the reconciliation pass already required by ADR 0002/
`DATA_MODEL.md` for a different reason (closing polling gaps), which also
covers scheduler-downtime gaps for free. Full reasoning in
`SYSTEM_DESIGN.md` §5.7.

## Consequences

**Positive:**
- The architecture is simple enough to build and operate as a solo-owned
  portfolio project while still demonstrating real system-design judgment
  (plane separation, enforced module boundaries, deterministic-before-AI
  ordering) rather than either over-engineering (unjustified microservices/
  Kafka/K8s) or under-designing (one undifferentiated FastAPI app with no
  internal structure).
- Fault isolation is explicit and bidirectional: DataOps AI being down
  cannot affect either upstream pipeline (no credential or call path the
  pipelines depend on), and either upstream pipeline's outage or schema
  drift degrades DataOps AI gracefully (per-pipeline connector isolation,
  defensive normalization, schema_drift incidents) rather than crashing
  it (`SYSTEM_DESIGN.md` §7).
- The Intelligence Plane being optional/removable is a concrete,
  demonstrable property, not just a claim: the system functions (detects
  and lists incidents) with zero LLM calls if a key is absent or the
  provider is down.
- Every "avoid X" item in the initial constraints (Kafka, Kubernetes,
  microservices, multiple vector DBs, unneeded agent frameworks) is
  addressed by a specific, volume-grounded rejection rather than silently
  complied with — making the trade-off reasoning itself part of the
  portfolio artifact.

**Negative / accepted trade-offs:**
- If any individual plane's load profile changes dramatically (e.g., many
  more pipelines, or an LLM-heavy workload), the modular monolith would
  need deliberate extraction work later; accepted because premature
  extraction now has a real cost (operational complexity) against a
  speculative future benefit.
- Two independent per-pipeline collectors (vs. one generic poller) is more
  code to maintain than a single abstraction, accepted because it honestly
  models a real schema difference rather than hiding it (§C above).
- Single-Postgres-instance choice (data + vectors) means DataOps AI's own
  database is a more central dependency than it would be if metrics and
  vectors were split across specialized stores; accepted because its
  own-store failure mode is already designed for (collectors retry,
  reconciliation self-heals, §7) and because operating one database is
  simpler than operating three.
- In-process scheduling means scheduling availability is coupled to API
  process availability; accepted given the minutes-scale tolerance of
  this project's detection cadence and the existing reconciliation
  backstop.

## Addendum (Phase 0.1 remediation)

An independent architecture reviewer conditionally approved Phase 0 and
required remediation on several items before Phase 1 (`docs/_team_tasklist.md`
"Phase 0.1"). The remediation is detailed in `docs/SYSTEM_DESIGN.md`
§12–§15, not duplicated here; this addendum records the two places where
remediation sharpens or adds to a decision this ADR already made, since an
ADR should reflect its decision's current, accurate form.

- **New explicit deployment constraint, not previously stated**: the
  modular-monolith decision (above) always implied a single backend
  process, but this ADR never said so outright. `SYSTEM_DESIGN.md` §14.1
  now states it as a hard MVP constraint — exactly one API/scheduler
  process/container at a time, no horizontal replica scaling — because
  the in-process scheduler's overlap-prevention guarantee (§14.2,
  APScheduler's `max_instances=1`) only holds within a single process.
  This doesn't change the modular-monolith decision; it makes explicit an
  assumption the decision was always relying on.
- **Corrected claim**: this ADR's Alternative H and the main text
  elsewhere implied (via `SYSTEM_DESIGN.md`'s original §6 wording, now
  fixed) that the Intelligence Plane is invoked "exactly once" per
  incident. `SYSTEM_DESIGN.md` §14.5 corrects this to **at-least-once,
  made safe by idempotent upserts and idempotent incident creation**, not
  a scheduler-level exactly-once guarantee this architecture does not
  provide. No decision in this ADR depended on the stronger (incorrect)
  phrasing — the idempotency mechanisms that make at-least-once safe were
  already the actual design — so this is a correction to documentation
  accuracy, not a reversed decision.
- The simulation-isolation design (`SYSTEM_DESIGN.md` §12), the
  connector-health/pipeline-health three-way state
  (`SYSTEM_DESIGN.md` §13), and the public-demo-vs-private-operator
  architecture boundary (`SYSTEM_DESIGN.md` §15, input to
  `docs/adr/0004-public-demo-isolation.md`) are all elaborations within
  this ADR's existing decision (modular monolith, plane separation,
  deterministic-detection-first, advisory-only recovery) — none of them
  required revisiting the modular-monolith-vs-microservices or any other
  alternative already decided above.

Status remains **Proposed** pending the Phase 0.1 consolidation
(`docs/ARCHITECTURE_REVIEW.md`, team-lead).

## References

- `docs/REPOSITORY_ANALYSIS.md` — verified upstream facts this decision is
  grounded in.
- `docs/DATA_MODEL.md` — canonical metadata model and sync strategy the
  Data Plane implements.
- `docs/adr/0002-metadata-integration.md` — settled decision on pull-based
  polling vs. webhooks/log-shipping/Realtime-only; not re-litigated here.
- `docs/SYSTEM_DESIGN.md` — full architecture detail: diagrams, component
  responsibility table, module boundaries, sequence diagram, failure-mode
  analysis, and the complete trade-off writeups this ADR summarizes,
  including §12–§15's Phase 0.1 remediation.
- `docs/adr/0004-public-demo-isolation.md` — qa-security-engineer's ADR for
  the public-demo/private-operator split, built on `SYSTEM_DESIGN.md` §15's
  architecture input.
