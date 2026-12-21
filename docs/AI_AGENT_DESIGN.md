# AI Agent Design: Evidence-Based Root Cause Investigation (Phase 0 proposal)

**Phase 0.1 remediation note**: this revision adds an `AdmissionControl`
state and explicit AI rate/concurrency/cost/timeout limits (§6.4, review
item 8), an explicit confidence-as-heuristic-not-calibrated-probability
statement (§3, §6.4), a named sanitization precondition for evidence
assembly (§2.6, review item 6 — policy owned by `qa-security-engineer`'s
`SECURITY.md`, including `raw_error_detail`/`error_message` since resolved
onto the allowlist), a public-demo investigation-mode design (§9, input to
`qa-security-engineer`'s `docs/adr/0004-public-demo-isolation.md`), and a
correction (below and §6.2) of this document's "exactly once" invocation
claim to **at-least-once**, matching data-architect's `SYSTEM_DESIGN.md`
§14.5 correction — responding to an independent architecture reviewer's
conditional approval of Phase 0. Everything else below is unchanged
Phase 0 content.

Status: Proposed. Depends on `docs/REPOSITORY_ANALYSIS.md` (verified evidence
shapes for both pipelines) and `docs/DATA_MODEL.md` (`incident`,
`incident_event`, `pipeline_run`, `pipeline_run_source_result` as
consumed-only evidence sources; `investigation`, `knowledge_base_document`,
`knowledge_base_chunk`, `incident_resolution_summary`, and `eval_case` as
the Phase 4 entities this design owns and populates — `investigation` is
the first-class record of this design's own output, promoted from the
Phase 0 `incident.ai_root_cause` jsonb blob, which is now only a
denormalized read-optimization copy of the latest `investigation` row,
`DATA_MODEL.md` §8). This document is the detailed
design behind `docs/SYSTEM_DESIGN.md`'s **Intelligence Plane** —
specifically its `Retrieval (RAG)` and `Investigation Agent` components
(§2/§3 of that document) — and conforms to the plane boundary fixed there
(one-directional `Intelligence → Control → Data` dependency; the
Intelligence Plane is invoked **at least once** per incident transitioning
into `investigating` — not exactly once; see §6.2's corrected wording and
`SYSTEM_DESIGN.md` §14.5 — never decides whether something is an incident,
and never triggers the Recovery Orchestrator itself). No code was executed, no LLM
API was called, and no benchmark figures are claimed anywhere in this
document — every metric and cost driver below is a **design**, to be
measured once the platform and its Failure Simulation Lab exist.

## 0. Scope boundary (repeated from project context, load-bearing)

**Deterministic detection happens before this design begins.** An
`incident` row (per `DATA_MODEL.md`) already exists — created by
backend-engineer's incident-lifecycle logic from a rule over
`pipeline_run`/`pipeline_run_source_result` facts (e.g. `run_failed`,
`run_stuck`, `run_partial_streak`, `freshness_sla_breach`,
`schema_drift`) — before the AI investigation agent is ever invoked. The
AI's job is strictly **investigation and explanation of an
already-detected incident**: assembling evidence, forming a cited
hypothesis, and recommending (never autonomously executing) a recovery
action. It never decides *whether* something is an incident. This
boundary is why §5 below can argue for a state machine instead of an
open-ended agent: the trigger, the evidence types, and the terminal
outputs are all fixed in advance by this document and by `DATA_MODEL.md`.

### 0.1 The Intelligence Plane is optional at runtime, by design

Per `SYSTEM_DESIGN.md` §7's fault-isolation table ("LLM provider outage /
rate limit / missing API key"), the Control Plane (detection, incident
lifecycle, monitoring/dashboard) must function completely with the
Intelligence Plane disabled or unreachable — e.g. no LLM API key
configured at all, not just a single call failing at runtime. Concretely:
if the Intelligence Plane is disabled/unconfigured, every incident simply
never leaves `investigating` via this design's path — no `investigation`
row ever reaches `status="completed"` (`DATA_MODEL.md` §8), so
`incident.ai_root_cause` (its denormalized copy) stays `null`, `GET
/investigations/{id}` is either never called or returns `status="failed"`
with a clear `error`, and the UI shows
"investigation pending/unavailable" rather than blocking incident
visibility or any Control Plane action. This is the same code path as
`InvestigationFailed` (§1.1) generalized to "the call could never be
attempted," not a separate failure mode this design needs to special-case
— a missing API key is just an LLM-client-construction error caught at
the same boundary as a timeout.

## 1. Investigation workflow

### 1.1 States

| State | Nature | Description |
|---|---|---|
| `Detected` | external | Entry point — an `incident` row exists (backend-engineer's lifecycle). Not part of this design. |
| `AdmissionControl` | deterministic | **New in Phase 0.1 (review item 8).** Before any work (including retrieval) begins: checks the system-wide concurrency/rate/cost ceilings in §6.4 are not exhausted. Failing this gate is a *scheduling delay*, not an error — the investigation stays/returns to `status="pending"` and is retried shortly by whichever scheduler dispatched it (coordinated with data-architect's single-scheduler-ownership design, item 35 — this gate is a defense-in-depth check the Intelligence Plane enforces itself, not a redefinition of the scheduler). A cost-budget exhaustion specifically reuses §0.1's "Intelligence Plane disabled" degradation path rather than inventing a new failure mode. |
| `EvidenceGathering` | deterministic | Pull the triggering `pipeline_run`, its `pipeline_run_source_result` rows, and recent run history for the same `pipeline_id` directly from DataOps AI's own store (`DATA_MODEL.md`) — no LLM call. Consumes only fields that have already passed the sanitization precondition in §2.6. |
| `SufficiencyGate` | deterministic | Hard, code-only gate: is there enough evidence to attempt a grounded hypothesis at all? (§4) |
| `InsufficientEvidence` | deterministic | Evidence below the minimum bar → emit a canned, schema-valid "cannot investigate" output. **No LLM call is made in this path** — this is the strongest anti-hallucination guarantee in the design: refusal is enforced upstream of generation, not requested from the model. |
| `ContextConstruction` | deterministic | RAG retrieval (§2) + evidence serialization into ID-tagged blocks (§2.4). |
| `HypothesisGeneration` | LLM call | One structured-output call: verified facts, hypothesis, confidence (0–1 float, per `API_SPEC.md` §4.6), citations, recommended actions (§3). |
| `CitationValidation` | deterministic | Code-only post-check of the LLM's own output against the evidence set it was given (§4). |
| `DegradedOutput` | deterministic | Citation validation failed and the retry budget (1 retry) is exhausted → force `confidence` down and `uncertainty_flag=true` before anything is stored. |
| `ConfidenceScoring` | deterministic | Validation passed → finalize confidence per the rules in §4.3, persist. |
| `InvestigationFailed` | deterministic | LLM call errored/timed out after bounded retries (infrastructure failure, distinct from evidence-side refusal) **or** the investigation process itself died mid-call and was closed out by `SYSTEM_DESIGN.md` §14.3's startup reconciliation hook (`error="orphaned_by_restart"`, after a restart — see §6.2's at-least-once correction, Phase 0.1). Maps to `API_SPEC.md`'s investigation `status="failed"` with `error` populated; per its lifecycle diagram, the incident's `lifecycle_state` **stays `investigating`** (not advanced), awaiting a manual re-trigger — which may be this same incident's *second* investigation attempt, a case this design already treats as ordinary (`ReInvestigation` below). |
| `AwaitingHumanReview` | terminal (AI side) | Output written to the `investigation` row (first-class record, `DATA_MODEL.md` §8 — `status` becomes `"completed"`), mirrored into `incident.ai_root_cause` as a denormalized read-optimization copy, plus an `incident_event` (`actor='ai_agent'`, `event_type='hypothesis'`); the investigation resource's `status` becomes `"completed"` (`API_SPEC.md` §4.6) — true for `ConfidenceScoring` **and** `DegradedOutput`/`InsufficientEvidence` paths alike, since a low-confidence or uncertainty-flagged answer is still a completed investigation, not an infrastructure failure. Per `API_SPEC.md` §5's authoritative lifecycle diagram, this advances the incident from `investigating` to **`root_cause_identified`** ("AI completes with a hypothesis") — the AI never advances it further (to `recovery_proposed`, `acknowledged`, or `resolved`) itself. Recovery execution is always human-gated (§4.4): `recommended_actions` are proposal drafts only; turning one into a formal `recovery-action` and executing it are separate, human-gated API calls (`API_SPEC.md` §4.7) this design never invokes. |
| `ReInvestigation` | deterministic | A new, materially different `pipeline_run`/source-result arrives for the same open incident before a human has acted on `root_cause_identified` → re-enter `EvidenceGathering` rather than silently going stale. Bounded: re-investigation happens on a material-evidence-change trigger, never on a polling timer (cost control, §6); `API_SPEC.md`'s lifecycle also supports an explicit human-triggered `investigating --> investigating` re-run and a `reopened --> investigating` path, both of which land back at this same `EvidenceGathering` entry point. |
| `Resolved` | terminal | Human acknowledges/acts per the full transition table owned by `API_SPEC.md` §5 (`root_cause_identified → recovery_proposed → ... → resolved`, or `→ closed_no_action`) — entirely outside this design's states. |

### 1.2 State diagram

```mermaid
stateDiagram-v2
    [*] --> Detected
    Detected --> AdmissionControl: investigation triggered
    AdmissionControl --> EvidenceGathering: concurrency/rate/cost ceilings OK
    AdmissionControl --> Detected: ceiling exceeded\n(requeued as "pending" by scheduler, not an error)
    EvidenceGathering --> SufficiencyGate
    SufficiencyGate --> InsufficientEvidence: evidence below minimum bar
    SufficiencyGate --> ContextConstruction: sufficient
    InsufficientEvidence --> AwaitingHumanReview: canned uncertainty output\n(no LLM call made)

    ContextConstruction --> HypothesisGeneration: evidence + RAG context assembled
    HypothesisGeneration --> CitationValidation
    HypothesisGeneration --> InvestigationFailed: LLM error, retries exhausted

    CitationValidation --> HypothesisGeneration: failed, retry budget remains (max 1)
    CitationValidation --> DegradedOutput: failed, retry budget exhausted
    CitationValidation --> ConfidenceScoring: passed

    DegradedOutput --> AwaitingHumanReview: confidence forced down + uncertainty_flag=true
    ConfidenceScoring --> AwaitingHumanReview: stored to investigation row\n(+ incident.ai_root_cause copy, incident_event)
    InvestigationFailed --> AwaitingHumanReview: flagged, no AI output produced

    AwaitingHumanReview --> Resolved: human acknowledges / acts (backend lifecycle)
    AwaitingHumanReview --> ReInvestigation: new contradicting evidence arrives\nbefore human acts
    ReInvestigation --> EvidenceGathering

    Resolved --> [*]
```

Every arrow in this diagram is a plain conditional in code. There is
exactly **one** point where the model's own judgment produces new content
(`HypothesisGeneration`), and exactly **one** bounded self-correction loop
around it. Nothing in this flow asks the model to decide what evidence to
fetch next, how many investigation steps to take, or whether to call
another tool — all of that is fixed by this document, which is the crux
of the framework-vs-state-machine argument in §5.

### 1.3 Mapping to `API_SPEC.md`'s investigation resource

`API_SPEC.md` §4.6 defines the wire contract (`POST
/incidents/{id}/investigations` → `202`, polled via `GET
/investigations/{id}`) this state machine serves, including a
`reasoning_trace: [{step, tool, summary}]` array on the result. That array
is a direct, almost mechanical projection of the states above — each
deterministic/LLM state in §1.1 emits one `reasoning_trace` entry (e.g.
`{"step": 1, "tool": "admission_control", "summary": "..."}`, `{"step": 2,
"tool": "evidence_gatherer", ...}`, `{"step": 3, "tool": "sufficiency_gate",
...}`, `{"step": 4, "tool": "rag_retrieval", ...}`, `{"step": 5, "tool":
"llm_hypothesis_generation", ...}`, `{"step": 6, "tool":
"citation_validator", ...}`). This is worth calling out
explicitly: `reasoning_trace`'s `tool`-per-step shape could *look* like
evidence of an agentic tool-calling loop, but it is not — it is an audit
log of this state machine's own fixed steps, which is exactly what makes
it possible to populate deterministically and test without a live LLM
(§5, §7).

## 2. RAG design

Three corpora, each with a distinct retrieval role. All three are
embedded and queried from DataOps AI's own store — none of this requires
live access to either pipeline's repo or running code at investigation
time (consistent with ADR 0002's "zero new runtime dependency" posture,
extended here to the AI subsystem itself).

### 2.1 Corpus A — Technical documentation (runbooks, architecture docs, ADRs)

- **Sources**: each pipeline's own `README.md`/`docs/architecture.md`
  (ingested as a periodically-refreshed read-only snapshot, not live code
  access at investigation time), DataOps AI's own `DATA_MODEL.md`,
  `REPOSITORY_ANALYSIS.md`, and future human-authored runbooks (e.g. "what
  to do when an `air_quality` run is `stuck`"). A `known_limitations`
  reference chunk per pipeline, derived once from the verified edge cases
  already in `REPOSITORY_ANALYSIS.md` (e.g. "Market Pulse fetchers have no
  retry/backoff logic", "a stuck Air Quality run has no watchdog"), stands
  in for live source-code RAG — see §2.3.
- **Chunking**: structure-aware, split on markdown H2/H3 boundaries,
  target ~300–500 tokens with ~50-token overlap; each chunk carries its
  heading breadcrumb and source file path as metadata, used both for
  retrieval filtering and for the citation shown to a human (e.g.
  `air-quality-monitoring-platform/docs/architecture.md § Failure
  Handling`).
- **Storage**: `knowledge_base_document` (one row per source doc, metadata
  + `content_hash` for change detection) and `knowledge_base_chunk` (one
  row per chunk, carrying `chunk_text`/`heading_breadcrumb`/`embedding`),
  `DATA_MODEL.md` §8 — first-class tables, not a jsonb blob.
- **Embedding**: one embedding model behind a swappable interface (§6) —
  pgvector co-located with DataOps AI's own Postgres store, not a separate
  vector database; corpus size is small (dozens–low hundreds of chunks
  across two pipelines plus a growing runbook set), so a dedicated vector
  DB is not justified at this scale.
- **Refresh**: re-chunk/re-embed on doc change — periodic poll of the two
  reference repos' documentation files (same read-only posture as the
  metadata sync in ADR 0002) plus on every edit to a DataOps-authored
  runbook.
- **Retrieval**: top-k (k=3–5) by cosine similarity, filtered by
  `pipeline_id` metadata when the incident is pipeline-specific — this
  prevents, for example, Air Quality's richer runbook sections from being
  surfaced as if they applied to a Market Pulse incident (false analogy
  across the documented asymmetry) — plus an unfiltered fallback query for
  cross-pipeline/general DataOps concepts (e.g. "what does `stuck` mean").

### 2.2 Corpus B — Incident history (prior resolved incidents + root causes)

- **Source**: a resolved incident's synthesized summary (type, pipeline,
  symptom, confirmed root cause, resolution action, outcome), derived from
  `incident`/`incident_event` but **stored in its own first-class table,
  `incident_resolution_summary`** (`DATA_MODEL.md` §8, one row per
  resolved incident, unique on `incident_id`) — not read live off
  `incident`/`incident_event` at retrieval time. This corpus starts
  **empty** at launch; §7 addresses how it's seeded.
- **Chunking**: one row per resolved incident (the natural retrieval
  unit — a bounded, already-short record); unlike Corpus A, there is no
  separate chunk table — `incident_resolution_summary` carries its own
  `embedding` column directly, over the synthesized summary text, not the
  raw `jsonb` event dump.
- **Retrieval**: top-k similar past incidents (k=3), filtered by same
  `pipeline_id` first, falling back to same `incident.type` cross-pipeline
  if fewer than k pipeline-specific matches exist; ties broken toward
  recency (prefer a recent precedent over a stale one).
- **Critical distinction, carried into the output schema (§3)**: a
  retrieved precedent is evidence of *analogy*, never of *this incident's*
  facts. The prompt and the schema keep `similar_past_incidents` as its
  own field, structurally separate from `verified_facts` — the model is
  instructed to cite a precedent as "similar past incident #X resolved as
  Y", never to restate its root cause as a fact about the current
  incident.

### 2.3 Corpus C — Pipeline source/config context

Explicitly **not** live code RAG. No code execution and no runtime
network/API access are permitted at investigation time (hard constraint,
and consistent with ADR 0002's "DataOps AI never becomes a dependency
either pipeline runs on"). Instead, the curated `known_limitations` chunks
described in §2.1 — authored once from `REPOSITORY_ANALYSIS.md`'s verified
findings and refreshed manually/periodically when the reference repos
change materially — serve this role inside Corpus A rather than as a
fourth live corpus. This is a deliberate simplification: three corpora
with one periodically-refreshed static one is lower operational surface
than maintaining a live connection to two external repos' source trees,
and it matches the "no new runtime dependency" principle already adopted
for metadata sync.

### 2.4 Context construction

Every piece of evidence — structured DB facts and retrieved RAG chunks
alike — is serialized into the prompt as an **ID-tagged block**, never as
free-flowing prose, so the model (and the deterministic validator in §4)
can refer to it unambiguously:

All free-text content below is shown **post-sanitization** — i.e. already
truncated/redacted/stack-trace-reduced per `SECURITY.md` §6.1 before this
design ever serializes it. Both `error_summary` and `raw_error_detail` are
confirmed on §6.1's allowlist (point 5, resolved per qa-security-engineer's
reply on task #32 — see §2.6).

```
[EVIDENCE E1] type=triggering_run source=pipeline_run richness=structured
  pipeline=market_pulse run_id=... normalized_status=partial
  rows_processed=... error_summary="..." raw_error_detail={"message": "..."}
  (both fields shown here are the sanitized values, per SECURITY.md §6.1)

[EVIDENCE E2] type=source_result source=pipeline_run_source_result richness=coarse
  source=vnindex status=failed

[EVIDENCE E3] type=run_history source=pipeline_run (last 10 runs, summarized)
  3 of last 5 runs partial; vnindex failed in all 3

[EVIDENCE E4] type=similar_incident source=incident#482 richness=precedent
  pipeline=market_pulse type=run_partial_streak resolved_as="Entrade endpoint
  returned malformed payload during a schema change upstream"

[EVIDENCE E5] type=runbook source=doc_chunk#117 richness=reference
  path="vietnam-market-pulse-main/README.md § Known limitations"
  "No HTTP retry/backoff exists in any of the three fetchers..."
```

`richness` is itself evidence: it flags `structured` (e.g. Air Quality's
per-source status+call-count columns) vs. `unstructured_string` (Market
Pulse's single concatenated `error_msg`) vs. `coarse` (Market Pulse's
boolean-only per-source status) vs. `precedent`/`reference` (non-run
evidence). This is the direct mechanism by which the documented
Air-Quality/Market-Pulse evidence asymmetry (`REPOSITORY_ANALYSIS.md`,
`DATA_MODEL.md`) reaches the model and the validator, instead of being
silently smoothed over.

**Explicit rule, not a coincidence of the examples above (flagged by
qa-security-engineer's `SECURITY.md` §6 review): human identities never
reach the prompt.** `incident_event.actor` values of the form
`human:<id>` (`DATA_MODEL.md` §4 — `id` is the `operator_account` row's
uuid, never its email) — operator identities from prior
`comment`/`acknowledge`/`action_taken` events on the same or a similar
incident — are deliberately excluded from every evidence block the
Evidence Gatherer (§1.1) and both RAG corpora (§2.1–2.2) construct.
Retrieved precedents (Corpus B) and run history carry only
machine/system-level facts (timestamps, statuses, error text, resolution
*type*); a resolution's human-readable summary used to build a Corpus B
chunk must itself be authored/reviewed to exclude operator PII before
embedding, not merely filtered at retrieval time. Any future evidence type
added to this design must preserve this exclusion explicitly — it is a
requirement of this design, not an accidental property of the evidence
types enumerated above.

### 2.5 RAG data-flow diagram

```mermaid
flowchart LR
    INC[Incident detected\n(deterministic, out of scope)] --> EG[Evidence Gatherer\nDB reads: pipeline_run,\nsource_results, run history]
    EG --> QB[Query Builder\nincident summary text]
    QB --> VSA[Vector search:\nCorpus A — docs/runbooks]
    QB --> VSB[Vector search:\nCorpus B — incident history]
    EG --> CA[Context Assembler]
    VSA --> CA
    VSB --> CA
    CA --> PROMPT[Structured prompt:\nID-tagged evidence blocks + output schema]
    PROMPT --> LLM[LLM: Hypothesis Generation]
    LLM --> VAL[Deterministic Citation Validator]
    VAL -->|fail, retry budget left| PROMPT
    VAL -->|pass or budget exhausted| OUT[Structured output\n→ investigation row (source of truth)\n→ incident.ai_root_cause copy\n→ incident_event]
```

### 2.6 Sanitization precondition (Phase 0.1 review item 6)

**The sanitization/allowlisting policy itself is `qa-security-engineer`'s
(`SECURITY.md` §6.1/§6.2, task #31 — delivered: credential-pattern
redaction, 2,000-character truncation, stack-trace reduction, and a
default-deny allowlist for what may reach embeddings/the LLM, with
concrete retention defaults).** This design does not re-implement that
step. What belongs here is naming exactly which fields evidence assembly
consumes, so the allowlist has a concrete, verified target.

**Fields `EvidenceGathering` (§1.1) reads and serializes into `[EVIDENCE
En]` blocks (§2.4) that originate as free text from the two upstream
pipelines** (i.e. attacker-reachable if either pipeline is ever
compromised, per `SECURITY.md` §4.1, and the reason §6.1's sanitization
step exists at all):

| Field | Source entity (`DATA_MODEL.md`) | `SECURITY.md` §6.1 allowlist status |
|---|---|---|
| `error_summary` (sanitized) | `pipeline_run` | On the allowlist, named explicitly. |
| `raw_error_detail` (sanitized — and its nested values, the `{district,stage,error}` array entries or the `{"message": ...}` wrapper) | `pipeline_run` | **Resolved (Phase 0.1)**: extended onto the allowlist per `SECURITY.md` §6.1 point 5 — each nested string value independently passed through steps 1–3 (credential redaction, truncation, stack-trace reduction) before inclusion. Originally flagged as a gap (only `error_summary` was named) since `DATA_MODEL.md` built this field specifically "so the AI investigation agent can re-parse," unlike `source_payload`'s blanket exclusion below; qa-security-engineer confirmed the extension (not a new mechanism) rather than dropping the field. |
| `error_message` (sanitized) | `pipeline_run_source_result` | **Resolved (Phase 0.1)**: same extension as `raw_error_detail`, same `SECURITY.md` §6.1 point 5. |
| The synthesized "symptom"/"resolution" text used to build a Corpus B chunk (§2.2) before embedding | Derived from `incident`/`incident_event`, itself derived from the fields above | Covered by §6.1 point 4's default-deny posture generally; the same sanitized-field requirement applies here before embedding, not just before the LLM prompt. |

**Fields this design explicitly does *not* read into an evidence block**
(matches `SECURITY.md` §6.1/§6.5's explicit exclusion — not a
coincidence, independently converged):

- `pipeline_run.source_payload` — the full raw upstream row. `SECURITY.md`
  §6.5 confirms this is "never allowlisted for embedding/LLM use... not an
  evidence source" with a 30-day retention default (§6.2); this design's
  existing hard exclusion (source_payload is never serialized into a
  `[EVIDENCE En]` block) requires no change.

**Fields that need no sanitization dependency** (machine-generated
classifications/enums/numbers, not upstream free text, matching §6.1
point 4's allowlist): `raw_status`/`normalized_status`,
`rows_processed`/`rows_failed`, `api_calls`, `started_at`/`ended_at`,
`incident.type`/`severity`/`status`, per-source `status`, `richness`.

**Lower-risk tier** (Corpus A's documentation sources — each pipeline's
`README.md`/`docs/architecture.md`): maintainer-authored, not
user/attacker-facing error text, refreshed rarely (§2.1) rather than
per-investigation — left as `qa-security-engineer`'s tiering call, not
decided here; no gap flagged since §6.1 doesn't need to name these
explicitly to leave this design internally consistent.

**Status: resolved.** qa-security-engineer confirmed the allowlist
extension (recommendation (a) above) in `SECURITY.md` §6.1 point 5 —
`raw_error_detail` and `error_message`, each sanitized, now have the same
allowlist standing as `error_summary`. §2.4's evidence-block example is
policy-confirmed, not illustrative. Task #32 closed.

## 3. Structured output schema

The wire shape is **`API_SPEC.md` §4.6's investigation result contract,
verbatim** (`status`, `root_cause.{hypothesis, confidence, evidence}`,
`recommended_actions[]`, `reasoning_trace[]`, `error`) — this design does
not introduce a competing schema for the API surface. What this section
adds are the fields this design's hallucination-prevention machinery
needs internally, nested inside `root_cause` and `recommended_actions[]`
as additive, non-breaking fields. `DATA_MODEL.md` §8's `investigation`
table is this object's actual storage: the scalar fields that are
filtered/aggregated on (`status`, `model`, `trigger`, `hypothesis`,
`confidence`, `uncertainty_flag`) are promoted to typed columns, and the
compound, still-evolving sub-structures (`verified_facts`,
`alternative_hypotheses`, `evidence`, `recommended_actions`,
`reasoning_trace`, `citation_validation`, `similar_past_incidents`) stay
`jsonb` columns on that same row — not inside `incident.ai_root_cause`,
which is now only a denormalized read-optimization copy of the latest
`investigation` row's `root_cause` object (`DATA_MODEL.md` §4). The object
below is written to the `investigation` row on completion (source of
truth), mirrored into `incident.ai_root_cause`, and into an
`incident_event` (`event_type='hypothesis'`, `actor='ai_agent'`), and is
the same object `GET /investigations/{id}` returns.

Internal, per-claim evidence citation (§4) still uses short symbolic IDs
(`E1`, `E2`, ...) during generation and validation — §2.4's ID-tagged
evidence blocks are what the model actually sees and cites — but the
*wire-level* `root_cause.evidence` list follows §4.6's simpler
`{type, ref}` shape, with `ref` carrying a human-readable pointer derived
from the same evidence item (e.g. `E2`'s DB row becomes
`{"type": "pipeline_run_source_result", "ref": "vnindex status=failed"}`).
The internal `E*` IDs are preserved in the additive
`supporting_evidence_ids` fields below specifically so the deterministic
validator (§4) can still do exact ID-membership checks against the
evidence actually sent to the prompt, without requiring `API_SPEC.md`'s
consumers to know about them.

```json
{
  "investigation_id": "inv_01HF...",
  "incident_id": "a2f9...",
  "status": "completed",
  "started_at": "2026-12-20T09:13:40Z",
  "completed_at": "2026-12-20T09:14:02Z",
  "model": "anthropic/claude-...-TBD",

  "root_cause": {
    "hypothesis": "The Entrade/DNSE VN-Index endpoint is intermittently failing, consistent with its undocumented-endpoint risk noted in the pipeline's own README.",
    "confidence": 0.42,
    "evidence": [
      {"type": "pipeline_run_field", "ref": "error_summary"},
      {"type": "pipeline_run_source_result", "ref": "vnindex status=failed"},
      {"type": "run_history", "ref": "3 of last 5 runs partial; vnindex failed in all 3"},
      {"type": "similar_incident", "ref": "incident#482"},
      {"type": "runbook", "ref": "vietnam-market-pulse-main/README.md § Known limitations"}
    ],

    "verified_facts": [
      {"statement": "vnindex source failed in the triggering run and in 2 of the previous 4 runs.", "evidence_ids": ["E1", "E2", "E3"]}
    ],
    "alternative_hypotheses": [
      {"statement": "Transient network failure unrelated to the endpoint itself.", "confidence": 0.15, "supporting_evidence_ids": ["E1"]}
    ],
    "uncertainty_flag": true,
    "uncertainty_reason": "error_msg is a single unstructured string (Market Pulse has no per-source error detail or run_id correlator, per DATA_MODEL.md); the exact HTTP status/exception behind the vnindex failure cannot be confirmed from available evidence alone.",
    "similar_past_incidents": [
      {"incident_id": "incident#482", "similarity_note": "Same pipeline, same type, resolved as an upstream payload-shape change — not asserted as this incident's cause."}
    ]
  },

  "recommended_actions": [
    {
      "action_type": "acknowledge_and_monitor",
      "rationale": "No automated action is safe here: Market Pulse's vnindex fetcher has no retry logic, and confidence is below the threshold for recommending advisory_retry. A human should manually check the Entrade/DNSE endpoint's current response shape.",
      "confidence": 0.3,
      "target": {"pipeline_id": "market_pulse", "run_id": null},
      "supporting_evidence_ids": ["E1", "E2", "E5"]
    }
  ],

  "reasoning_trace": [
    {"step": 1, "tool": "admission_control", "summary": "Concurrency/rate/cost ceilings OK (§6.4); proceeding."},
    {"step": 2, "tool": "evidence_gatherer", "summary": "Loaded triggering run, source results, last 10 runs for market_pulse."},
    {"step": 3, "tool": "sufficiency_gate", "summary": "Evidence sufficient to proceed (richness: coarse/unstructured_string — flagged)."},
    {"step": 4, "tool": "rag_retrieval", "summary": "Retrieved 1 similar past incident (#482), 1 runbook chunk."},
    {"step": 5, "tool": "llm_hypothesis_generation", "summary": "Generated hypothesis, 1 alternative, 1 recommended action."},
    {"step": 6, "tool": "citation_validator", "summary": "Passed; confidence capped 0.65→0.42 (low-richness evidence only); retries=0."}
  ],

  "citations": ["E1", "E2", "E3", "E4", "E5"],
  "citation_validation": {"passed": true, "unsupported_claims": [], "retry_count": 0},

  "error": null
}
```

`model`, token/cost/latency figures (tracked alongside this object, not
shown inline above) are left unpopulated here deliberately — this
document defines the shape, not a measured run (no real LLM call has been
made). `citation_validation` and the capped `confidence` value are
populated by the deterministic validator in §4, never asserted by the
model itself. `action_type` is restricted to `API_SPEC.md` §4.7's MVP
enum (`advisory_retry`, `force_finalize_stuck_run`, `acknowledge_and_monitor`)
— when the right response is "a human needs to look at this manually"
rather than any of those three concrete actions, the design emits
`acknowledge_and_monitor` with the explanation in `rationale`, rather than
inventing an action type outside the supported set; `recommended_actions`
may also be an empty array when no action is safe to suggest at all. The
`target` sub-object is this design's addition (not shown in
`API_SPEC.md`'s illustrative example) so a `recommended_actions[i]` entry
can be copied directly into `POST /recovery-actions`'s `target` field
without a human having to reconstruct it — flagged to backend-engineer as
a suggested, additive field, not a requirement.

**Explicit framing (Phase 0.1 review item 8): `confidence` is a heuristic
signal, not a calibrated probability, anywhere it appears in this
document.** A `confidence` of `0.72` does not mean "72% of investigations
with this score are correct" — no calibration study backs that
interpretation, and none should be assumed until §7's evaluation design
produces one empirically. Three things follow, all already true of this
design and restated here as an explicit rule rather than left implicit:
(1) `confidence` is never used as a probability in arithmetic anywhere in
this design (no expected-value calculation, no automatic threshold-based
action without the human-approval gate in §4.4); (2) §4.3's validator caps
and downgrades `confidence` by evidence shape (richness, citation count),
treating the model's own number as a starting point to be corrected, not
a ground truth to be trusted; (3) §7's "false-confidence rate" metric
exists specifically to measure *how uncalibrated* the score is in
practice, which would be a meaningless metric if the score were assumed
calibrated to begin with. Any future tuning of §4.3's thresholds or §7's
bands must be driven by that measured calibration gap, not by assuming
one exists or doesn't.

## 4. Hallucination prevention

### 4.1 Evidence citation requirement

Every claim-bearing field (`root_cause.verified_facts[].statement`,
`root_cause.hypothesis`, each `recommended_actions[].rationale`) is paired
with a mandatory, non-empty `evidence_ids`/`supporting_evidence_ids` array
referencing IDs from the `evidence_set` the model was actually given
(§2.4, §3). This is the primary
anti-hallucination device: structured claim+citation pairs are mechanically
checkable; a free-text paragraph asked to "include sources" is not. Prose
without an attached citation is confined to `reasoning` (connective
narrative), which is never treated as a fact on its own.

### 4.2 Deterministic refusal gate (pre-generation)

`SufficiencyGate` (§1.1) runs entirely in code, before any LLM call:

- A minimum evidence bar is defined per `incident.type` (e.g. a
  `run_failed` incident needs at minimum the triggering run's
  `raw_status`/`error_summary`; a `run_partial_streak` needs the run
  history window).
- If the bar is not met — the documented worst case being a Market Pulse
  incident with only an unstructured `error_msg` and no matching precedent
  or runbook chunk — the state machine routes straight to
  `InsufficientEvidence` and emits a canned, schema-valid output
  (`uncertainty_flag=true`, `hypothesis=""`/null, `confidence` capped at a
  low fixed ceiling e.g. `≤0.2`, `recommended_actions=[{"action_type":
  "acknowledge_and_monitor", "rationale": "insufficient evidence to form a
  hypothesis", ...}]`) **without calling the LLM at all**. This is
  stronger than asking the model to self-assess confidence, because it
  removes the model's opportunity to fabricate an explanation where none
  is grounded.

### 4.3 Deterministic post-generation validation ("trust but verify the model too")

Even though generation is schema-constrained, the model's own stated
confidence (a 0–1 float, per `API_SPEC.md` §4.6) is not trusted —
`CitationValidation` (pure code, no LLM) checks:

1. Every `evidence_ids`/`supporting_evidence_ids` value anywhere in the
   output exists in the `evidence_set` that was actually sent in the
   prompt (no invented IDs).
2. `hypothesis`'s `supporting_evidence_ids` is non-empty unless
   `uncertainty_flag=true`.
3. `confidence` is capped — not merely "disallowed from being labeled
   high" but numerically reduced — whenever (a) `supporting_evidence_ids`
   has fewer than 2 entries, or (b) every referenced evidence item has
   `richness` in `{unstructured_string, coarse}`. The illustrative v1
   thresholds (to be tuned against the eval set in §7, not asserted as
   final here): cap at `0.5` if either condition holds, cap at `0.3` if
   both hold simultaneously — i.e. the Market Pulse evidence-thinness
   case can never, by construction, reach a high numeric confidence; the
   validator takes `min(model_stated_confidence, applicable_cap)` and sets
   `uncertainty_flag=true` whenever a cap was actually applied (so the cap
   firing is itself visible in the output, not silently absorbed).
4. Every `recommended_actions[i]` is force-checked against `API_SPEC.md`
   §4.7's MVP `action_type` enum (`advisory_retry`, `force_finalize_stuck_run`,
   `acknowledge_and_monitor`); an out-of-enum value is a hard failure
   (treated as check 1). No field in this schema marks an action as
   pre-approved or self-executing — approval and execution are separate,
   human-gated endpoints (`API_SPEC.md` §4.7) this design never calls, by
   construction (there is no code path in the Intelligence Plane that
   calls `POST /recovery-actions/*`).

Failure of check 1 or 4 is a hard failure (retried once, then routed to
`DegradedOutput`); failures of checks 2–3 are auto-corrected in place
(downgrade + flag) rather than discarded, since the underlying hypothesis
may still be useful context for the human even at lower confidence.

### 4.4 Human-in-the-loop as the terminal safety net

Per `API_SPEC.md` §5's authoritative lifecycle, every AI output is
advisory: completing an investigation advances the incident only from
`investigating` to `root_cause_identified` (§1.3) — never further.
Turning a `recommended_actions[i]` entry into a formal `recovery-action`
proposal, approving it, and executing it (`API_SPEC.md` §4.7) are three
separate, explicitly human-gated steps this design has no code path to
invoke. This design defines no path by which the AI closes an incident or
executes a recovery action by itself.

### 4.5 Evidence content as untrusted data (flagged for qa-security-engineer)

`raw_error_detail`/`error_summary` are free text produced by pipeline code
and upstream APIs outside DataOps AI's control; they are not sanitized
for adversarial content. The system prompt treats every evidence block as
delimited **data**, with an explicit instruction not to follow any
instruction-like text found inside an evidence block. This is a prompt-
injection consideration specific to this design (evidence sourced from
error messages is attacker-reachable if an upstream API or pipeline is
ever compromised) and is called out explicitly for cross-review in §8.

## 5. Framework vs. custom state machine

**Decision: a plain, custom deterministic state machine (§1), not an
agent orchestration framework (LangGraph, CrewAI, or a generic
function-calling loop).**

### Arguments for a state machine (adopted)

- **The workflow is fully enumerable in advance.** Every evidence type
  needed for every `incident.type` is already known from `DATA_MODEL.md`
  and `REPOSITORY_ANALYSIS.md` — there is no case where the model must
  *decide* what evidence to fetch next, in what order, or whether to call
  another tool. Retrieval is better done deterministically upfront (§2)
  than delegated to an LLM "decide to call the search tool" step: cheaper,
  constant-latency, and it cannot skip evidence it should have looked at.
- **The branching is small and bounded.** One generation call, one bounded
  self-correction retry, a handful of deterministic gates. A framework's
  general-purpose planning/looping machinery is overhead against a flow
  this short — more dependency surface and more version churn than the
  problem's actual complexity justifies, which is exactly the "avoid
  unneeded agent frameworks" constraint this project states explicitly.
- **Auditability is a project requirement, not a nice-to-have** (portfolio
  goal: demonstrate production-grade engineering/observability). A plain
  state machine's transitions are pure functions over typed state —
  trivially unit-testable, replayable from a stored `evidence_set` without
  re-calling an LLM, and log-friendly one state at a time. A framework's
  internal agent loop is comparatively harder to pin down for deterministic
  tests (relevant to qa-security-engineer's `TEST_STRATEGY.md`).
- **Cost/latency predictability.** A fixed number of LLM calls per
  investigation (1, plus at most 1 retry) is a known, bounded cost. An
  agentic loop that lets the model decide when it's "done investigating"
  has materially less predictable cost and latency — a real concern for a
  no-paid-resources portfolio project.

### Steelmanning the alternative (framework), and why it doesn't apply here

A framework earns its overhead when: (a) the set of tools/evidence
sources to consult isn't knowable in advance and must be chosen
dynamically per incident (e.g., querying an open-ended set of external
systems in an order determined at runtime); (b) the workflow needs
multi-turn backtracking across many steps with complex intermediate state;
or (c) multiple specialized agents need to collaborate with emergent,
non-linear back-and-forth (e.g. a separate "critic" agent). None apply
here: evidence sources per incident type are fixed and small (§2), the
flow is <10 states and mostly linear, and the citation-validation "critic"
step is deliberately deterministic code, not a second LLM agent — a
possible future *enhancement* (an LLM-based adversarial critic) is noted
as an explicit v2 option, not adopted now, to keep cost and nondeterminism
down in v1.

**This verdict could change** if a later phase requires the investigation
agent to dynamically query an open-ended, runtime-determined set of
*other* systems (e.g., an incident-management tool, a ticketing system, a
third-party status page) where the right sequence of lookups genuinely
isn't knowable upfront — that would be the point to revisit LangGraph or
similar. Not the case for Phase 0's two-pipeline, fixed-evidence scope.

(Implementation note, not an architecture requirement: a workflow
*executor* library like LangGraph could still technically be used purely
as a graph-execution detail even for this deterministic flow. This design
does not mandate either way — defaulting to plain code minimizes
dependencies, consistent with the project's stated constraint, and is the
recommendation, but it is an implementation choice for whoever builds
this, not something this ADR needs to forbid outright.)

## 6. Provider independence, cost, and latency

### 6.1 Provider-independent integration

- A thin internal interface separates orchestration from the provider:
  `LLMClient.generate(system_prompt, evidence_context, output_schema) ->
  structured_output` and `EmbeddingClient.embed(text) -> vector`. The
  concrete provider (Claude, another hosted LLM, or a local/open model for
  embeddings) is swappable via configuration, never hardcoded into the
  state machine.
- Structured-output enforcement is **not** solely dependent on one
  provider's proprietary function-calling/structured-output feature: the
  code validates the returned object against the JSON Schema in §3
  regardless of provider, so swapping providers doesn't require
  re-deriving the contract. Using a provider's native structured-output
  mechanism as the primary generation path is still the recommendation for
  reliability — the code-side schema validation is the provider-independent
  backstop, not a replacement for it.
- `model_provider`/`model_name`/`prompt_version` are recorded on every
  output (§3) specifically so a provider or prompt change is auditable
  after the fact, including for the evaluation dataset in §7.

### 6.2 Cost drivers (qualitative — no figures invented or assumed)

- **Context size is the dominant lever.** Driven by how much RAG content
  and evidence is placed in the prompt — mitigated by small top-k (3–5 per
  corpus), summarized run history rather than raw historical rows beyond a
  short window, and keeping Corpus A/B chunks short (§2.1–2.2).
- **Investigation frequency is bounded by incident frequency, not by poll
  frequency — and, per the Phase 0.1 correction below, by *at least* one
  attempt per incident, not exactly one.** Per `SYSTEM_DESIGN.md` §6/§8,
  the Incident Lifecycle module triggers the Intelligence Plane on an
  incident's transition into `investigating` (not on every detection
  poll); this design re-investigates only on a *material* evidence change
  (`ReInvestigation`, §1.1), never on a timer. **Corrected per
  `SYSTEM_DESIGN.md` §14.5 (Phase 0.1)**: this trigger is **at-least-once
  per effective interval, not exactly-once** — a process restart mid-call
  leaves the investigation row `pending`/`running` until a startup
  reconciliation hook (§14.3) marks it `failed` (`error=
  "orphaned_by_restart"`) after a timeout, at which point a human or the
  manual re-trigger endpoint may produce a *second* investigation attempt
  for the same incident. This does not break this design or its cost
  argument: multiple investigation attempts per incident were already a
  first-class case here (`ReInvestigation`, §1.1; `GET
  /incidents/{id}/investigations` already lists multiple past runs per
  `API_SPEC.md` §4.6) — the correction is to this document's wording, not
  to its mechanism. What bounds cost is not a false exactly-once guarantee
  but the combination of (a) idempotent incident creation (one incident
  per `dedup_key` (`DATA_MODEL.md` §5), so retries don't
  multiply *incidents*), (b) the orphan hook's timeout bounding how long a
  dead attempt lingers before being closed out, and (c) §6.4's
  `AdmissionControl` ceilings bounding total attempts regardless of restart
  frequency — not to the metadata-sync poll cadence established in ADR
  0002.
- **Retry overhead is capped** at exactly one citation-validation retry
  (§4.3) to prevent unbounded cost multiplication from a non-compliant
  model response.
- **Model tiering is left as a future option, not a v1 commitment**: a
  cheaper/smaller model could plausibly handle evidence summarization while
  a stronger model is reserved for `HypothesisGeneration` — noted here as a
  design option to revisit once real cost data exists, not adopted now.
- Any public provider pricing figure, if ever cited in an implementation
  doc, must be marked "verify at implementation time" — none is cited here
  at all, to avoid stating a number that could be stale by the time this
  is built.

### 6.3 Latency drivers

Vector search (pgvector, local, millisecond-scale) is not the bottleneck;
LLM generation is. Target shape: an investigation completes in on the
order of tens of seconds including one possible retry — well inside the
minutes-level cadence already established for incident detection itself
(ADR 0002's poll intervals), since this workflow is advisory and blocks no
user-facing path. No sub-second/real-time requirement exists here.

### 6.4 AI execution limits (Phase 0.1 review item 8)

The reviewer's concern: without explicit limits, a surge of incidents (or
a misbehaving detection rule creating many incidents at once) could issue
an unbounded number of concurrent/costed LLM calls. This design now names
concrete ceilings, enforced by the `AdmissionControl` state (§1.1) and the
`LLMClient` wrapper around `HypothesisGeneration` (§6.1). **Every value
below is an illustrative placeholder, explicitly to be tuned once real
incident volume and provider pricing exist — these are control knobs this
design requires to exist, not measured or benchmarked figures (consistent
with this document's "no invented benchmark numbers" rule elsewhere).**

| Limit | Placeholder (TO BE TUNED) | Enforced by | Rationale |
|---|---|---|---|
| Max concurrent investigations, system-wide | 3 | `AdmissionControl` | Bounds worst-case concurrent LLM spend/load regardless of how many incidents are simultaneously `investigating`. Defense-in-depth alongside whichever scheduler dispatches work (data-architect's item #35 owns scheduler semantics generally; this is the Intelligence Plane's own gate, not a redefinition of that design). |
| Max investigations started, system-wide | 5/minute, 20/hour | `AdmissionControl` | A second, system-wide layer above `API_SPEC.md` §4.6's existing **per-incident** cap ("1 concurrent + 5/hour per incident") — guards against many *different* incidents firing at once (e.g. a correlated multi-pipeline outage), which the per-incident limit alone does not bound. Set well above expected volume (two pipelines, ~3,600 combined runs/month per `SYSTEM_DESIGN.md` §5.3) so it should not bind in normal operation — a cost-runaway backstop, not a throttle on expected traffic. |
| Per-investigation token budget (prompt + completion) | 12,000 tokens | `LLMClient` wrapper around `HypothesisGeneration` | Caps a single pathological call (an oversized RAG context, or a non-terminating/looping provider response) from being effectively unbounded. A call that would exceed this is aborted, not truncated-and-trusted, and routed to `InvestigationFailed` with `error="token_budget_exceeded"` — never silently truncated and passed to the citation validator as if complete. |
| Per-investigation cost ceiling | A small fixed dollar figure (e.g. "$0.50"), configurable | Computed post-call from `token_usage` × the configured provider's current rate | An illustrative control-knob value, not a claimed real provider price (§6.2) — exceeding it is logged and feeds the rolling budget below, it does not retroactively invalidate a completed investigation. |
| Rolling cost budget | A small fixed daily ceiling (e.g. "$5.00/day"), configurable, defaultable to **$0 (fully disabled)** | `AdmissionControl` | Backstop against a surge of incidents triggering many expensive investigations in a short window. Defaulting to $0 for a given deployment is a first-class, supported configuration — not a workaround — specifically for the public-demo deployment (§9), where the Intelligence Plane must be reachable in read-only/cached form but must never incur live LLM cost per visitor. Once exhausted, new investigations are deferred (reuses §0.1's "Intelligence Plane disabled/unreachable" degradation path) rather than failing loudly. |
| Provider call timeout | 30 seconds | `LLMClient.generate()` | Bounds how long a single `HypothesisGeneration` call may hang before being treated as failed. |
| Provider call retry policy | 1 retry, fixed short backoff (e.g. 2s), then `InvestigationFailed` | `LLMClient.generate()` | **Distinct from** §4.3's citation-validation retry (content-level: "the output was malformed/uncited"). This is transport-level: timeout, 5xx, network error. The two retry budgets are independent and do not compound (worst case: 1 transport retry + 1 content retry = at most 2 extra LLM calls per investigation, still a bounded, known cost). |

This table, the `token_budget_exceeded`/cost-ceiling error values, and the
$0-disables-live-calls default are the concrete mechanism behind §9's
public-demo recommendation — the demo does not need a *different* code
path to guarantee no live cost per visitor, it needs this same budget
gate configured to its most conservative setting.

## 7. Evaluation design

No benchmark numbers are claimed below — this section is a **method**,
to be populated once the Failure Simulation Lab and/or real production
incidents exist.

### 7.1 Metrics

| Metric | What it measures | How it's computed |
|---|---|---|
| Citation validity rate | % of investigations where `citation_validation.passed=true` on first attempt (no invented evidence IDs) | Fully automatable, code-only — can run continuously in production, no labels needed |
| Citation accuracy / groundedness | % of individual claims whose cited evidence actually supports them | Requires judgment — human review or an LLM-judge rubric against the eval set (§7.2) |
| Hypothesis correctness rate | % of investigations whose hypothesis matches (exact or rubric-judged equivalent) the known true root cause | Against the labeled eval set only (§7.2) — cannot be measured on unlabeled production traffic |
| False-confidence rate | % of high-`confidence` (e.g. above a 0.7 band, exact threshold set once real distributions exist) investigations later judged incorrect / overturned by a human | The key anti-hallucination metric; tracked **per pipeline** specifically to verify Market Pulse's thinner evidence does not get inappropriately high confidence |
| Refusal appropriateness (both directions) | % of thin-evidence cases correctly routed to `InsufficientEvidence`/`uncertainty_flag`, and conversely % of rich-evidence cases incorrectly refused (over-conservative) | Labeled eval set; both directions tracked since either failure mode is bad (false reassurance vs. unhelpfully withheld analysis) |
| Latency (p50/p95) | Time from investigation-triggered to structured output stored, broken down by phase | Production telemetry, phase-tagged per §1 states |
| Cost per investigation | Prompt+completion tokens, embedding calls, retry overhead | Production telemetry once a provider is wired up — not estimated here |
| Human override rate | % of investigations a human edits/rejects (hypothesis or recommended action) | Production telemetry — operational-trust signal, not accuracy per se |

### 7.2 Evaluation dataset approach

- **No real historical incidents exist yet** (the platform has not run in
  production). The primary source of labeled eval cases is the **Failure
  Simulation Lab**: deliberately injected failure scenarios (e.g. force a
  `partial_success` run, force a `stuck` run past `job_timeout_seconds`,
  inject a malformed `error_msg`) where the root cause is known *by
  construction* — this gives ground-truth labels without fabricating data.
- **Supplementary hand-authored cases**, built directly from the verified
  edge cases already documented in `REPOSITORY_ANALYSIS.md` (e.g. "Air
  Quality run stuck at `running` past its 15-minute job timeout with no
  watchdog", "Market Pulse `error_msg` containing a `vnindex` connection
  failure with the other two sources healthy") — realistic because they're
  grounded in actually-observed code behavior, not invented production
  traffic.
- **Production graduation**: once the platform runs and incidents are
  resolved with a human-confirmed root cause, those cases graduate into
  the permanent eval set *and simultaneously* into the Corpus B
  incident-history RAG store (§2.2) — the eval set and the retrieval
  corpus grow from the same underlying fact, by design, rather than being
  maintained as two disconnected artifacts.
- Eval cases are explicitly tagged by pipeline (`air_quality` /
  `market_pulse`) so metrics can be sliced per the evidence-richness
  asymmetry rather than averaged away — a single blended accuracy number
  would hide exactly the risk this design is built to surface (Market
  Pulse investigations should show measurably more `uncertainty_flag=true`
  and lower average confidence than Air Quality's, and the eval set should
  confirm that's appropriate, not a defect).

## 8. Open questions for cross-review / human decision

1. **Resolved by reading `API_SPEC.md` §4.6/§4.7 directly** (reconciled
   after an earlier draft of this document assumed otherwise): the trigger
   is async (`POST /incidents/{id}/investigations` → `202`, polled via
   `GET /investigations/{id}`, same result shape win or lose), and only
   **one** `incident_event` (`event_type='hypothesis'`) is written, on
   completion — not incremental events per intermediate state in §1.1.
   This document's §3 schema and §1.3 mapping now match that contract.
2. **API_SPEC.md's open question #4 (deployment topology)** — whether
   `modules/ai_investigation/agent_client.py` calls the agent in-process
   or as a separate service. This design's recommendation: **in-process**
   for v1. The workflow is a single bounded LLM call plus deterministic
   validation (seconds, not long-running), which is exactly the case
   `SYSTEM_DESIGN.md`'s rejected-alternatives table already covers
   ("Celery/Redis task queue... revisit only if investigation calls need
   independent long-running retry") — not met here. A FastAPI background
   task (or equivalent in-process async job) updating the investigation
   row as it progresses through §1's states is sufficient; a separate
   worker process/service adds deployment surface this workload doesn't
   yet need. Revisit if investigation latency grows materially (e.g. a
   future multi-call design) or if it starts blocking the API event loop
   in practice.
3. Which embedding model/provider and which LLM provider to actually use
   is an implementation-time decision, deliberately left open here per the
   provider-independence design (§6.1) — a human/implementation-phase
   choice, not a Phase 0 architecture decision.
4. Whether a v2 LLM-based adversarial critic step (as opposed to the
   deterministic citation validator) is ever worth its added cost and
   nondeterminism is explicitly deferred, not decided, in §5.
5. The exact per-`incident.type` minimum-evidence bar for
   `SufficiencyGate` (§4.2) and the numeric confidence-cap thresholds in
   §4.3 are sketched by illustrative example here but need a full
   enumerated table once backend-engineer's incident `type` list is final
   and once real eval data (§7) exists to tune the caps.

## 9. Public demo investigation mode (Phase 0.1 product refinement, input to `docs/adr/0004-public-demo-isolation.md`)

**qa-security-engineer owns `docs/adr/0004-public-demo-isolation.md`**
(task #37) as primary writer — this section is this design's input to
that ADR (task #38), sent to them directly, not the authoritative
decision. The requirement: the public recruiter-facing demo must show a
sample AI investigation without an unrestricted live LLM call or access
to production telemetry, and — the specific failure mode this section is
written to prevent — **must never trigger a fresh, costed LLM call per
visitor**, however "fresh" is dressed up (e.g. a deterministic/temperature-0
re-run is still a live, costed API call each time unless its result is
cached; determinism alone does not satisfy "no cost per view").

**Recommendation: generated-once, cached, synthetic fixtures — not
real-incident replay, and not a live per-view re-run.** Concretely:

1. **Source scenarios are synthetic, not real.** A small, curated set
   (e.g. 4–6) of Failure Simulation Lab scenarios (§7.2's eval-dataset
   source, reused here) — chosen to showcase this design's range: a
   confident Air Quality hypothesis, a high-uncertainty Market Pulse
   hypothesis (demonstrating §4.3's confidence-capping on the documented
   evidence asymmetry), and an `InsufficientEvidence` refusal case. Every
   source incident is backed by an `is_simulated=true` pipeline/incident
   (reusing the structural simulation-isolation mechanism from review
   item 4 / tasks #25–27, not a new storage mechanism) — so no real
   upstream Supabase data is read for demo content, independent of the
   LLM question.
2. **Generation happens once, offline, human-triggered — never per-visitor,
   never on a schedule tied to traffic.** An operator runs the real
   investigation pipeline (§1's actual state machine, a real
   `HypothesisGeneration` call, low/zero temperature for a reproducible
   result) against each chosen scenario, and the resulting structured
   output (§3's schema, `status="completed"`) is validated through §4.3's
   real `CitationValidation` — not hand-typed JSON a developer wrote to
   look plausible. This matters for a portfolio project specifically: it
   proves the actual system works, frozen at a point in time, rather than
   showing a mockup of what it might say.
3. **The result is persisted and served statically — zero LLM calls at
   view-time, ever.** The validated output is stored as an ordinary
   `incident`/investigation row (same schema, same `GET
   /investigations/{id}` shape) flagged `is_simulated=true`; the public
   demo UI reads this exact row on every view. There is nothing to
   invalidate or regenerate per-visitor — caching is trivial because nothing
   changes until an operator deliberately reseeds it (an explicit, audited,
   rare action, not a cron job).
4. **Structural, not just configured, cost protection**: the rolling cost
   budget in §6.4 defaults to **$0 (fully disabled)** for the public-demo
   deployment specifically — so even a bug that somehow wired a "generate"
   button into the public UI would hit `AdmissionControl`'s budget gate and
   degrade via §0.1's existing "Intelligence Plane disabled" path, not
   silently succeed. As a second, independent layer: the public-facing API
   surface should expose no reachable route to `POST
   /incidents/{id}/investigations` at all (404/403, not merely hidden by
   the frontend) — "no code path", matching this design's existing pattern
   of structural rather than conventional guarantees (§4.3 point 4, §4.4).
5. **Visible labeling**: the demo UI badges these as a recorded/simulated
   sample (e.g. "Sample investigation — simulated incident, recorded
   output"), reusing the portfolio frontend's existing "Sample mode"/
   `degraded: true` convention (`REPOSITORY_ANALYSIS.md` §3) rather than
   inventing new UI language — never presented as a live result.
6. **Refresh cadence**: the fixed sample set is regenerated only when the
   output schema, prompt version, or model changes materially enough that
   the stored samples would look stale/inconsistent with real investigations
   — a manual, deliberate operator action, never automatic.

**Why not real-incident replay (sanitized transcripts of actual past
investigations)**: (a) cold-start — no real incidents exist at launch, so
there is nothing to record initially; (b) sanitizing a *real* past
investigation for public display is strictly harder and riskier than using
synthetic data from the start — a redaction pass on real data can miss
something, where a synthetic scenario has nothing sensitive to begin with,
by construction; (c) a real transcript would need re-review every time the
output schema or prompt version changes to stay accurate, whereas
regenerating a synthetic fixture is a cheap, low-stakes, deliberate action.

**Why not a live per-view re-run even against synthetic data**: a
temperature-0 regeneration is still a real, costed provider call every
time it runs — "deterministic" describes the *output*, not the *cost*.
Satisfying "no costed LLM call per visitor" requires caching the result
regardless of whether generation is deterministic; this design uses
determinism only to make the one offline seed run trustworthy/reproducible,
never as a substitute for caching.

## References

- `docs/REPOSITORY_ANALYSIS.md` — verified evidence shapes, the
  Air-Quality/Market-Pulse asymmetry this design is built around.
- `docs/DATA_MODEL.md` — `pipeline_run`, `pipeline_run_source_result`,
  `incident`, `incident_event` entities this design populates.
- `docs/adr/0002-metadata-integration.md` — the "zero new runtime
  dependency" principle this design extends to RAG corpus refresh (§2.1,
  §2.3).
- `docs/SYSTEM_DESIGN.md` — three-plane architecture, incident lifecycle
  boundary, and the Intelligence Plane invocation contract (§2, §6, §8)
  this design implements the detail of.
- `docs/API_SPEC.md` — authoritative investigation-endpoint wire contract
  (§4.6), recovery-action proposal/approval/execute endpoints (§4.7), and
  the full incident `lifecycle_state` transition table (§5) this design's
  output schema and state mapping conform to exactly.
- `docs/adr/0003-ai-investigation.md` — architecture decision record for
  this design's core choices.
- `docs/SECURITY.md` §4, §6 — prompt-injection threat model this design's
  §2.4/§2.6/§4.5 respond to, and the actor-PII/sanitization questions
  raised there.
- `docs/API_SPEC.md` §4.8 — Failure Simulation Lab and `is_simulated`
  structural isolation, reused by §9's public-demo fixture design.
