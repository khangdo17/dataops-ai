# ADR 0002: Metadata Integration Strategy for Air Quality and Market Pulse Pipelines

## Status

Proposed

## Context

DataOps AI centralizes pipeline monitoring, data quality observability,
incident detection, AI-assisted root-cause investigation, and controlled
recovery for two existing, independently-owned pipelines:

- **Air Quality Monitoring Platform** (`air-quality-monitoring-platform-main`):
  Python ingestion on GitHub Actions, hourly cron (`7 * * * *`), writing to
  its own Supabase Postgres project. Run metadata lives in
  `air_quality_pipeline_runs`, with a verified SQL schema
  (`supabase/schema.sql`) including `run_id`, `status`, `rows_processed`,
  `rows_failed`, `error_message`, per-source status/call-count columns for
  Google Air Quality and Open-Meteo, and `started_at`/`ended_at`.
- **Vietnam Market Pulse** (`vietnam-market-pulse-main`): Python ingestion
  on GitHub Actions, `*/15 * * * *` cron, writing to a **separate**
  Supabase Postgres project. Run metadata lives in `pipeline_runs`, whose
  schema has **no SQL source of truth in the repo** — it is inferred
  from `pipeline/store.py`'s `insert()` call and `pipeline/run.py`'s
  payload (`run_at`, `status`, `rows_written`, `duration_ms`,
  `error_msg`, `sources` jsonb).

Both repos are explicitly out of scope for modification: see
`docs/REPOSITORY_ANALYSIS.md` for the full verified inventory (schemas,
scheduling, retry behavior, auth model, and known gaps). Full findings are
also summarized to data-architect for `SYSTEM_DESIGN.md`.

The hard constraint for this integration, set by the project owner: **no
new runtime dependency on DataOps AI may be introduced into either
pipeline.** Neither pipeline's code, GitHub Actions workflow, or Supabase
project configuration may be modified to accommodate DataOps AI. DataOps
AI must be a pure, read-only, independently-failing consumer.

A second constraint, following directly from the first: DataOps AI cannot
assume either pipeline's run-metadata schema is stable or complete. The
Market Pulse schema in particular is not version-controlled anywhere
accessible to this project.

## Decision

DataOps AI will integrate with both pipelines via **scheduled, read-only
polling of each pipeline's existing Supabase REST API**, using a
dedicated read-only credential per project, landing results into DataOps
AI's own canonical metadata store (`docs/DATA_MODEL.md`). Supabase
Realtime (`postgres_changes`) subscriptions may be added later as a
**supplementary, low-latency UI feed only** — never as the sole or
authoritative ingestion path, since a dropped Realtime connection must
not create an undetected gap.

Concretely:

1. A per-pipeline sync job runs on an interval that is a fraction of that
   pipeline's own declared cadence (poll every ~5 min for Market Pulse,
   cadence 15 min; poll every ~10–15 min for Air Quality, cadence 60
   min), reading only the two run-metadata tables
   (`air_quality_pipeline_runs`, `pipeline_runs`) via
   `SELECT`/REST `GET` with an anon or dedicated read-only role.
2. Each pipeline's rows are normalized into the shared `pipeline_run` /
   `pipeline_run_source_result` model (`docs/DATA_MODEL.md`), using an
   append-only-sweep + open-run-watch-list strategy to handle the fact
   that Air Quality rows are mutable (`PATCH`ed from `running` to a
   terminal status) while Market Pulse rows are insert-only.
3. A periodic full-reconciliation pass re-reads a trailing window of rows
   and compares a content hash to self-heal any gap a missed poll cycle
   left behind.
4. No table, column, RLS policy, trigger, or extension is ever added to
   either pipeline's Supabase project. If DataOps AI needs a credential
   it does not have today (e.g., a scoped read-only Postgres role instead
   of the anon key), that is an **operational request to the project
   owner** to create *inside their existing project*, not a schema change
   DataOps AI performs itself.
5. DataOps AI tolerates schema gaps explicitly: unknown/renamed columns
   are preserved verbatim in a `source_payload` jsonb field even when not
   yet normalized, so a Market Pulse schema that isn't version-controlled
   doesn't silently lose data when it drifts.

## Alternatives considered

### A. Pull-based polling (chosen)
**Pros:** Zero code change to either pipeline; works against exactly what
exists today (plain Supabase REST reads, same mechanism the portfolio
frontend already uses); naturally supports reconciliation/backfill by
simply re-querying a time/id window; failure is entirely contained to
DataOps AI's own job — a DataOps AI outage cannot affect either pipeline,
and a pipeline being down simply means DataOps AI's poll finds nothing
new.
**Cons:** Detection latency is bounded by poll interval, not instant;
requires DataOps AI to manage its own cursors/watch-lists per the mutable
vs. insert-only schema difference (addressed in `DATA_MODEL.md`).

### B. Webhooks (pipeline pushes events to DataOps AI)
Rejected. Requires adding an HTTP call (or a Supabase Database Webhook
configured against the pipeline's own project) that fires on every
insert/update to the run-metadata tables. Even though a Supabase Database
Webhook can technically be configured without touching the pipeline's
Python code, it still requires modifying the pipeline's **Supabase
project configuration** — the project owner explicitly treats "no new
runtime dependency on DataOps AI" as covering the whole pipeline,
including its managed infrastructure, not just its application code.
It would also make the pipeline's run completion observably depend on a
webhook delivery succeeding (retry/backoff semantics, failure handling)
to a system (DataOps AI) that did not previously exist — a new coupling
the pipelines' own authors never designed for, and one neither repo's
retry logic (verified in REPOSITORY_ANALYSIS.md) currently accounts for.

### C. Log shipping / GitHub Actions log scraping
Rejected as primary mechanism. Both pipelines print structured JSON
summaries to stdout (verified: `fetch_air_quality_weather.py` prints a
JSON block; `pipeline/run.py` prints human-readable lines, not JSON) but
GitHub Actions logs are not a stable, queryable, indefinitely-retained
data source, and scraping them would mean parsing CI log text rather than
querying structured rows already sitting in Postgres. It would also
require either a GitHub App/token with access to both (otherwise
unrelated) repositories' Actions logs — a broader, higher-privilege
credential footprint than read-only Supabase access to two tables — or
the pipelines adding a step to export logs elsewhere, which is again a
pipeline-side change. Not pursued.

### D. Realtime-only (Supabase `postgres_changes` subscription as sole ingestion path)
Rejected as the *sole* mechanism, though adopted as a supplementary
feed. A long-lived Realtime subscription is exactly what the portfolio
frontend already does for both pipelines' tables (verified in
REPOSITORY_ANALYSIS.md §3: `usePipelineHealth`, `useCrypto`), so it is
proven not to require any pipeline-side change. However, incident
detection is safety/observability-critical: a dropped WebSocket
connection, a DataOps AI process restart, or a missed event must not
silently create a detection gap with no independent backstop. Polling
with reconciliation provides that backstop; Realtime alone does not.

### E. Direct Postgres connection (vs. Supabase REST)
Considered and left open as an implementation detail, not a rejected
alternative. Either a direct `postgres://` read-only role or the existing
PostgREST-based REST API (what both pipelines' own ingestion code already
uses) satisfies the "read-only, no new runtime dependency" constraint
equally well. This ADR does not mandate one over the other; backend-engineer's
`API_SPEC.md` / connector implementation may choose based on operational
convenience (e.g., existing Supabase client libraries vs. a pooled
Postgres connection), as long as the credential used is read-only and
scoped to the run-metadata tables where possible.

## Rationale

The pull-based approach is the only option among those considered that
satisfies the hard "zero new runtime dependency" constraint literally and
completely: it touches neither pipeline's application code, CI workflow
files, nor Supabase project configuration. It also degrades gracefully in
both directions — a DataOps AI outage does not affect either pipeline
(unlike a pipeline depending on a successful webhook delivery), and a
pipeline outage is itself exactly the kind of signal DataOps AI exists to
detect (a gap where an expected run never appears), rather than something
the sync mechanism needs to specially handle.

It also directly matches the asymmetry found during repository analysis:
Air Quality's run rows are mutable and carry a stable `run_id`; Market
Pulse's are insert-only with no equivalent correlator and no
version-controlled schema at all. A polling design with an explicit
open-run watch list and periodic reconciliation is the simplest mechanism
that correctly handles both shapes without requiring either pipeline to
change to fit a single assumed shape.

## Consequences

**Positive:**
- Both pipelines remain entirely unaware DataOps AI exists; they can be
  modified, redeployed, or even deleted independently without any code
  change required on their side to accommodate DataOps AI.
- DataOps AI's metadata store is authoritative for cross-pipeline
  correlation, trend analysis, and incident history, without either
  source project needing to support that use case itself.
- The reconciliation pass bounds the blast radius of any missed poll
  cycle, making the system eventually consistent even under DataOps AI's
  own downtime.

**Negative / accepted trade-offs:**
- Detection latency is bounded below by the poll interval (minutes, not
  seconds) — acceptable for pipeline-health monitoring at these cadences
  (hourly / 15-minute pipelines), explicitly not acceptable if either
  pipeline's cadence were sub-minute in the future, which would need this
  ADR revisited.
- DataOps AI depends on Market Pulse's `pipeline_runs` schema remaining
  compatible with what was inferred from code (REPOSITORY_ANALYSIS.md
  §2); since no migration file exists there to diff against, a silent
  schema change upstream could only be caught by the sync job's own
  defensive parsing (columns missing/renamed) and should raise a
  DataOps-internal "schema drift" signal (tracked as `incident.type =
  'schema_drift'` in `DATA_MODEL.md`) rather than crash silently.
- Running two independent per-pipeline sync jobs (different intervals,
  different schemas, different cursor strategies) is more implementation
  surface than a single generic poller would be — accepted because the
  two schemas are genuinely different today and forcing one abstraction
  prematurely risks hiding that difference instead of modeling it (as
  `DATA_MODEL.md` does explicitly).
- DataOps AI needs its own credential-management process for two
  separate Supabase projects it does not own; provisioning those
  read-only credentials is an operational dependency on the project
  owner, tracked as an open question in `REPOSITORY_ANALYSIS.md`.

## Amendment (Phase 0.1, independent architecture review Item 3)

The **decision** above (pull-based polling, not push; reconciliation as a
backstop) is **unchanged and still Proposed.** What is amended is this
ADR's original characterization of that mechanism's correctness
properties, which an independent architecture review found overstated:
earlier revisions of `docs/DATA_MODEL.md` (referenced by this ADR's
Decision §2–3) described upsert-based replay as "converging to the same
state" regardless of delivery order. That characterization conflated two
distinct properties — idempotency against an *identical* replay (which
upsert alone does provide) and correctness against an *out-of-order*
replay (which it does not, without an additional guard). `DATA_MODEL.md`
§6 now names the actual mechanism (a monotonic per-pipeline collector-cycle
sequence guard, §6.1) that provides the latter, states plainly that no
"exactly-once" property is claimed anywhere (§6.0), and gives each of the
eight correctness concerns the review raised — stale-update protection,
transactional checkpointing, keyset pagination, concurrent-collector
locking, complete mutable-field hashing, per-source-result reconciliation,
unknown/unsupported status handling, and bounded late-update
reconciliation — its own named, concrete subsection. This ADR's references
below point readers to that corrected section rather than restating it
here, so the mechanism has exactly one authoritative description.

## References

- `docs/REPOSITORY_ANALYSIS.md` — verified schemas, scheduling, retry
  behavior, and known gaps for both pipelines and the portfolio frontend.
- `docs/DATA_MODEL.md` — canonical `pipeline_run` model, ERD, and §6's
  detailed, corrected sync-correctness mechanics (stale-update protection,
  transactional checkpointing, keyset pagination, concurrent-collector
  locking, complete mutable-field hashing, per-source reconciliation,
  unknown-status handling, bounded reconciliation guarantees) this
  decision depends on.
