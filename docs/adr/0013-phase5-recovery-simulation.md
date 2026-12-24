# ADR 0013: Phase 5 recovery and failure simulation

## Status

Accepted (MVP delivery sprint, 2026-12-24).

## Context

`API_SPEC.md` 4.7/4.8/6 and `DATA_MODEL.md` 7/9 specify advisory recovery and a sandboxed
failure lab. Some details conflicted with invariants added since (append-only incidents,
collectors unreachable from the control plane).

## Decision

- **Database enforces the gate.** `recovery_action` rows start as `proposed`; only the listed
  transitions are legal; `approved` and later need an approver, `executing` and later need an
  executor (CHECK constraints). Every status change needs a same-transaction row in the
  append-only `recovery_audit_event`. A simulated row's executor is always `mock_action`
  (trigger plus CHECK). One active action per incident (partial unique index).
- **No upstream effect.** `advisory_retry` records a human attestation.
  `force_finalize_stuck_run` sets `pipeline_run.manually_closed_at` in DataOps AI's own
  database; the sync engine never writes that column and the stuck rule skips such runs.
- **Recommendations are deterministic** and per incident type. An investigation may be linked
  to a proposal; the AI plane has no import path to recovery (rule R6).
- **Validation reads stored runs only.** It never polls a connector. It checks the frozen
  affected sources, or freshness / observation when there are none. After twice the declared
  interval without evidence the verdict is a failure. A passing verdict never resolves the
  incident: a human does.
- **Simulation** creates a new `sim_` pipeline per run, writes synthetic rows, and runs the
  real detector rules and incident lifecycle on it. The scheduled detector still evaluates real
  pipelines only. Two scenarios were added to the specified four: `pipeline_failure` and
  `connector_unavailable`. At most 20 simulations are active.
- **Cleanup closes, never deletes.** Open incidents are closed and audit rows are kept.

## Deviations from the design documents

- No `GET /audit-log` and no `GET /simulation/runs/{id}` (the list endpoint covers it).
- No `confidence` column: recommendations are deterministic and carry none.
- Two extra validation results, `condition_cleared` and `condition_persists`.
- `GET /recovery-actions` lists recent actions across incidents.
- The append-only rule uses triggers, not `REVOKE`, because one database role owns the schema.

## Consequences

Executing needs an admin with `recovery:execute`, which the bootstrap admin does not get by
default. Grant it deliberately with `create-operator --role admin --recovery-execute`.
Simulated rows accumulate; they are excluded from real metrics and pipeline lists.

## Endpoints (under `/api/v1`)

- `GET /incidents/{incident_id}/recovery-recommendations`
- `GET|POST /incidents/{incident_id}/recovery-actions`
- `GET /recovery-actions`, `GET /recovery-actions/{action_id}`, `GET /recovery-actions/{action_id}/audit`
- `POST /recovery-actions/{action_id}/approve`
- `POST /recovery-actions/{action_id}/reject`
- `POST /recovery-actions/{action_id}/execute`
- `POST /recovery-actions/{action_id}/validate`
- `GET /simulation/scenarios`, `GET|POST /simulation/runs`
- `DELETE /simulation/runs/{run_id}`
