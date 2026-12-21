# DataOps AI — Product Requirements Document

Status: Phase 0.1 (Architecture Review Remediation) complete. All statements below reflect design decisions made during Phase 0/0.1, not implemented or measured behavior.

## 1. Problem & Vision

Two independent personal-portfolio data pipelines (Air Quality, Market Pulse) run on GitHub Actions against independent Supabase projects, each writing its own execution-metadata table. Neither has centralized observability, deterministic incident detection, or any AI-assisted investigation. Failures are discovered manually.

DataOps AI is a third, independent platform that collects both pipelines' execution metadata read-only, detects incidents deterministically, investigates them with an evidence-grounded AI agent, and supports human-approved, strictly advisory recovery — without ever becoming a runtime dependency of the two pipelines it observes.

It is also the project's showcase of Data Platform Engineering, Observability, System Design, AI Engineering/RAG, and production-grade software engineering practice for a portfolio audience.

## 2. Users & Access Experiences

Per `docs/adr/0004-public-demo-isolation.md` (Final), DataOps AI has **two structurally separate access experiences**, not one undifferentiated app:

- **Private operator control center** (primary user: the project owner, sole operator — pipeline owner, incident approver, recovery executor): authenticated (JWT + `viewer`/`operator`/`admin` + `recovery:execute` scope), real operational metadata, full incident investigation, recovery recommendations and approval.
- **Public recruiter demo** (secondary users: portfolio visitors/recruiters): no login required, reads only `is_simulated=true` rows via the same isolation mechanism as the Failure Simulation Lab, a small curated set of pre-generated sample investigations, zero LLM calls at view-time ($0 cost budget), no reachable route to any state-changing or cost-incurring endpoint. Every sample is visibly labeled as recorded/simulated.

## 3. Scope (MVP)

Derived from `docs/SYSTEM_DESIGN.md`, `docs/API_SPEC.md`, `docs/AI_AGENT_DESIGN.md`, `docs/DATA_MODEL.md`.

- **Pipeline Registry**: register both pipelines, their source connectors (`pipeline_connector_credential`, read-only, never `service_role`), declared schedule cadence, freshness SLOs.
- **Observability**: execution history, success/failure/runtime/volume metrics, source availability, missing-telemetry and stuck-pipeline detection — via pull-based polling only (ADR 0002), with an explicit 3-way connector-health state (`healthy`/`failed`/`unknown`) so a DataOps-side collector fault is never misreported as a pipeline failure.
- **Data Quality**: schema-drift detection and completeness/freshness checks against the canonical run-metadata model (not the pipelines' business data tables — explicit non-goal, see §4).
- **Incident Management**: deterministic rule-based detection (always before any LLM call), the lifecycle in `API_SPEC.md` §5, correlation/dedup via a non-null `dedup_key` (run-triggered types key on the run id; episode-based types — freshness, drift, stuck-streak, connector-unavailable — key on a deterministic episode-boundary hash), uniform reopen-vs-new semantics, full audit trail via `incident_event` including a labeled `resolution_method` (`automated_revalidation` | `manual_override` | `system_detected_recovery` — all three still require a human-clicked resolve, never zero-click auto-resolve).
- **AI Investigation**: auto-triggered once per incident (at-least-once triggering, made exactly-once-stored by a DB unique index — not a false scheduler-level exactly-once guarantee); evidence-cited, schema-validated structured output persisted to a first-class `investigation` table; two-sided hallucination defense (pre-generation sufficiency gate + post-generation citation/confidence validator); explicit `AdmissionControl` limits (concurrency/rate/token/cost/timeout, placeholder values pending real traffic data); degrades to "disabled" gracefully with no effect on Control/Data planes.
- **Recovery Management**: advisory-only in MVP — `advisory_retry` (surfaces a manual-rerun deep link, makes no external call), `force_finalize_stuck_run` (DataOps-internal DB effect only), `acknowledge_and_monitor` (no-op); mandatory separate human approve + execute steps; **per-source validation** (checks the specific originally-affected source, not generic aggregate run status) via re-poll — with an explicit `is_simulated` branch so validation of a simulated recovery never polls a real connector; full audit log.
- **Failure Simulation Lab**: sandboxed scenario injection (10-scenario catalog in `docs/TEST_STRATEGY.md`), isolation enforced **structurally at the database level** — every simulation-adjacent row is pinned to `is_simulated=true` by composite foreign key (not just an application-layer convention), `pipeline_connector_credential` additionally `CHECK`-constrained to exclude simulated pipelines entirely, and the public demo reuses this same mechanism verbatim.
- **Dashboard**: pipeline overview, execution history, data-quality view, incident management, AI investigation view, recovery timeline, simulation-lab interface, architecture/performance documentation — with real and simulated data structurally distinguished throughout (not just visually).

## 4. Explicit Non-Goals (MVP)

- Automated recovery execution against either upstream pipeline (no write credential is held in MVP; a real executor is an explicit, separately-ADR'd Phase 2+ decision).
- True backfill/replay over arbitrary date ranges (neither pipeline's workflow accepts a date-range input today).
- Data-quality validation of the pipelines' actual business-data tables — only run-metadata is in scope.
- Kafka, Kubernetes, microservices, a dedicated vector database, Celery/a task broker, or a general agent orchestration framework — all evaluated and rejected in `docs/adr/0001-architecture.md` as unjustified at current/expected volume (~3,600 combined run rows/month). Documented as revisitable, not permanent.
- An agent framework or LLM-based adversarial critic for AI investigation (`docs/adr/0003-ai-investigation.md`) — a custom deterministic state machine is used instead; both are noted as v2-revisitable if investigation needs become open-ended.
- A live, visitor-triggered failure-simulation button on the public demo (`docs/adr/0004-public-demo-isolation.md` alternative 5) — the demo shows a fixed menu of pre-generated scenarios instead, to keep LLM cost at view-time strictly at $0.
- Horizontal scaling of the backend — MVP is an explicit single-process deployment constraint (`docs/SYSTEM_DESIGN.md` §14), which is what makes the in-process scheduler a true singleton without a distributed lock; revisit only with a Postgres-advisory-lock upgrade if ever needed.

## 5. Verified Constraints From Existing Systems

Full detail in `docs/REPOSITORY_ANALYSIS.md`. Summary:

- Air Quality's `air_quality_pipeline_runs` schema is SQL-verified and rich (run_id correlator, per-source status, structured-ish errors).
- Market Pulse's `pipeline_runs` schema has **no SQL/migration file in its repo at all** — entirely inferred from code, thinner, no run_id correlator, unstructured error string. This asymmetry is carried explicitly through `DATA_MODEL.md`/`AI_AGENT_DESIGN.md` (a `richness` concept) into AI evidence tagging, so the AI investigation design does not pretend parity between sources — confidence is numerically capped, not just softly worded, when evidence is thin.
- Neither pipeline exposes a programmatic re-run API — only a manual GitHub Actions `workflow_dispatch` UI trigger. This is the concrete reason MVP recovery is "surface a link," not "call an API."
- The portfolio frontend (`khangdo-portfolio-main`) has no auth anywhere (anon Supabase keys only) and already does read-only presentational display of both pipelines' run metadata — confirming no scope overlap. Its existing "Sample mode" UI convention is reused for the public demo's labeling, rather than inventing new language.

## 6. Open Questions Requiring a Human Decision

Consolidated and updated after Phase 0.1's independent architecture review. None are blocking; all block some piece of Phase 1+ implementation detail.

1. Exact live schema + RLS policies of Market Pulse's 4 Supabase tables — unverifiable from the repo.
2. Whether Air Quality needs/gets a stuck-run cleanup job upstream, or whether DataOps AI's own normalization is the only place "stuck" is ever handled.
3. What credentials DataOps AI will actually be granted per Supabase project (`SECURITY.md` recommends a newly-provisioned, scoped, read-only role over anon-key reuse).
4. ~~Public demo vs. login-walled dashboard~~ **Resolved**: both exist, structurally isolated (`docs/adr/0004-public-demo-isolation.md`).
5. Hosting target for the deployed environment (dedicated Supabase vs. other managed Postgres vs. self-hosted) — left open as a cost/preference choice.
6. Exact freshness-SLA multiplier (how many missed cadences before a `freshness_sla_breach` incident fires) — still no number set; also now applies to the new `connector_unavailable` debounce threshold (currently a placeholder: 3 consecutive poll failures).
7. DataOps AI's own data-retention policy — partially resolved: `SECURITY.md` §6.2 proposes concrete defaults (30 days raw/pre-sanitization payloads, indefinite sanitized metadata/incidents/AI output), explicitly marked as overridable, not final.
8. ~~Same-operator approve+execute for recovery~~ **Resolved**: yes for MVP, with one refinement — overriding a `recovery_failed` verdict specifically (`manual_override`) requires `admin`/`recovery:execute` scope, not plain `operator`, matching `/execute`'s own trust bar.
9. Per-incident-type minimum-evidence bar and numeric confidence-cap thresholds now have concrete placeholder values (caps of 0.5/0.3; `AdmissionControl` limits: 3 concurrent, 5/min, 20/hour, 12,000-token budget, 30s timeout) — still explicitly marked "to be tuned," not derived from real traffic/cost data.
10. LLM/embedding provider choice — deliberately left open for provider-independence.
11. **New**: public-demo router rate limit (proposed default: 60 req/min, 1,000/day), exact 4–6 sample-scenario selection, and whether to show aggregate-only demo analytics — all explicitly left to the project owner/implementer by `docs/adr/0004-public-demo-isolation.md`'s own Open Questions.
12. **New**: v0.1–v1.0 incremental release scope boundaries (see `docs/ROADMAP.md`) are a first cut, not validated against real build velocity.

## 7. Acceptance Criteria

See `docs/TEST_STRATEGY.md` and `docs/SECURITY.md` for the full checklists, split into Phase-0-verifiable (met now — document completeness, internal consistency, cross-review closure) and MVP-time (requires running code: detection latency, citation rate, false-approval rate, simulation-lab isolation test, etc.). `docs/ARCHITECTURE_REVIEW.md` tracks the independent reviewer's 8 items + product refinement, all resolved as of Phase 0.1.
