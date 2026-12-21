# ADR 0003: AI Root-Cause Investigation Architecture

## Status

Proposed

## Context

DataOps AI's Intelligence Plane (`docs/SYSTEM_DESIGN.md` §2) is invoked
at least once per `incident` transitioning into `investigating` — not
exactly once; `docs/SYSTEM_DESIGN.md` §14.5 (Phase 0.1 correction)
specifies at-least-once-per-effective-interval, made safe by idempotent
incident creation and a startup reconciliation hook (§14.3) rather than
any unsupported scheduler-level exactly-once guarantee — after
deterministic, rule-based detection has already created the incident over
verified `pipeline_run`/`pipeline_run_source_result` facts
(`docs/DATA_MODEL.md`). Its job is strictly **investigation and
explanation of an already-detected incident** — assembling evidence,
forming a cited hypothesis, and recommending (never autonomously
executing) a recovery action. `docs/SYSTEM_DESIGN.md` fixes the plane
boundary (one-directional `Intelligence → Control → Data` dependency, LLM
invoked only after incident creation, Recovery Orchestrator triggered only
on explicit human request) but explicitly defers the investigation
agent's internal design to this ADR and to `docs/AI_AGENT_DESIGN.md`.

Three design questions needed an explicit decision, each with real
downside if gotten wrong for a project whose stated goals include
production-grade engineering, auditability, and avoiding unneeded agent
frameworks:

1. **Orchestration mechanism**: should the investigation flow be driven by
   a general-purpose agent orchestration framework (LangGraph, CrewAI, a
   generic function-calling loop) or by a custom, bespoke deterministic
   state machine?
2. **Output shape**: should the LLM return free-form prose for a human to
   read, or a schema-constrained structured object?
3. **Evidence-grounding enforcement**: how are claims tied to evidence
   such that a hallucinated root cause (a response that sounds confident
   but isn't supported by what was actually retrieved) is caught before a
   human ever sees it — and such that Market Pulse's documented thinner
   evidence (`REPOSITORY_ANALYSIS.md` §2, no `run_id` correlator, a single
   unstructured `error_msg`, no per-source error detail) cannot produce
   artificially high confidence just because the model is willing to
   guess.

Full detail, including the state diagram, RAG design, and evaluation
approach, lives in `docs/AI_AGENT_DESIGN.md`; this ADR records the
decisions and their rationale.

## Decision

1. **Custom deterministic state machine, not an agent framework.** The
   investigation flow (`docs/AI_AGENT_DESIGN.md` §1) is a fixed sequence
   of states — evidence gathering, a sufficiency gate, context
   construction, one hypothesis-generation LLM call, deterministic
   citation validation with at most one bounded retry, and a terminal
   human-review state — implemented as plain code (a typed enum of states
   with transition functions), not via LangGraph, CrewAI, or an
   open-ended function-calling loop.
2. **Schema-constrained structured output**, not free-form prose, and
   conforming to `backend-engineer`'s authoritative wire contract
   (`docs/API_SPEC.md` §4.6) rather than a competing shape. Every
   investigation produces one JSON object (`docs/AI_AGENT_DESIGN.md` §3)
   with `root_cause.{hypothesis, confidence (0–1 float), evidence,
   verified_facts, alternative_hypotheses, uncertainty_flag}`,
   `recommended_actions[]` (restricted to `API_SPEC.md` §4.7's MVP
   `action_type` enum: `advisory_retry`, `force_finalize_stuck_run`,
   `acknowledge_and_monitor`), and a `reasoning_trace[]`/`citations` pair
   for audit — each claim-bearing field carries a mandatory
   `evidence_ids`/`supporting_evidence_ids` array. This object is
   validated against the schema in code regardless of which LLM provider
   produced it (provider independence, §6.1 of `AI_AGENT_DESIGN.md`).
3. **Evidence-citation requirement enforced twice, once before generation
   and once after**:
   - *Before*: a deterministic `SufficiencyGate` blocks the LLM call
     entirely when evidence is below a minimum bar for the incident type —
     the canonical case being a Market Pulse incident with only an
     unstructured `error_msg` and no matching precedent/runbook chunk — and
     emits a canned, schema-valid "insufficient evidence" output instead
     (a fixed low `confidence` ceiling, `uncertainty_flag=true`). No LLM
     call is made in this path.
   - *After*: a deterministic `CitationValidation` pass checks every
     `evidence_ids`/`supporting_evidence_ids` value actually exists in
     what was sent to the prompt, requires non-empty support for any
     non-`uncertainty_flag` hypothesis, and numerically caps `confidence`
     (not merely relabels it) whenever the supporting evidence is thin or
     exclusively low-`richness` (unstructured/coarse) — this is the
     mechanism that keeps Market Pulse investigations from reaching a high
     numeric confidence on weaker evidence than Air Quality's, by
     construction, not by asking the model to self-assess.
   - No `recommended_actions[i]` field marks an action as pre-approved or
     self-executing, and the validator hard-fails any `action_type`
     outside `API_SPEC.md` §4.7's MVP enum — there is no path in this
     design for the AI to call `POST /recovery-actions/*` itself or
     trigger the Recovery Orchestrator directly (consistent with
     `SYSTEM_DESIGN.md`'s MVP scope, which holds
     no upstream write credential at all).

## Alternatives considered

### A. Agent orchestration framework (LangGraph / CrewAI / generic function-calling loop)

Rejected for v1. These frameworks earn their complexity when the set of
tools/evidence sources to consult isn't knowable in advance and must be
chosen dynamically per run, when multi-turn backtracking across many steps
with complex intermediate state is needed, or when multiple specialized
agents must collaborate with emergent, non-linear back-and-forth. None of
these apply here: the evidence needed for every `incident.type` is fully
enumerable today from `DATA_MODEL.md` and `REPOSITORY_ANALYSIS.md`, the
flow is under ten states and mostly linear, and there is exactly one LLM
call plus one bounded retry. Adopting a framework here would add
dependency surface and version churn disproportionate to the workflow's
actual branching complexity — directly against this project's stated
"avoid unneeded agent frameworks" constraint — while making the flow
*harder* to unit-test deterministically (a stated project goal, given its
emphasis on auditability/observability) than plain transition functions
over typed state. `docs/SYSTEM_DESIGN.md`'s own rejected-alternatives
table independently reaches the same conclusion ("Fixed, small step
sequence; a bespoke provider-independent client is simpler and equally
capable") and defers the final call to this ADR.

This verdict is explicitly revisitable: if a later phase needs the
investigation agent to query an open-ended, runtime-determined set of
*other* systems (a ticketing system, a third-party status page) where the
right sequence of lookups genuinely isn't fixed in advance, that is the
point to reconsider a framework — not Phase 0's two-pipeline, fixed-evidence
scope.

### B. Free-form prose output with "please cite your sources" prompting

Rejected. A free-text response asked to include citations is not
mechanically checkable — there is no reliable way for code to verify that
a prose citation like "according to the run history" actually points at a
real, specific evidence item without another LLM call to re-interpret the
prose (adding cost, latency, and a second source of hallucination risk).
A schema with mandatory `evidence_ids` arrays turns citation-checking into
a deterministic string-membership test against the evidence set that was
actually sent to the model — cheap, exact, and runs on every investigation
in production without incurring any additional model cost.

### C. Trust the model's self-reported confidence without a post-hoc validator

Rejected. Asking the model to self-assess confidence and refuse when
unsure is weaker than enforcing both ends in code. Per the Phase 0.1
reframing in `AI_AGENT_DESIGN.md` §3/§6.4, this design never assumes the
model's stated confidence is calibrated in the first place — it has no way
to verify calibration without the labeled eval set in §7, so it treats
every stated confidence as an uncalibrated heuristic input to be capped
and downgraded, never as ground truth. This rejection holds even under the
more generous assumption a self-assessment-only design would need: even a
model that were well-calibrated *on average* could still emit a
confident-sounding answer on thin evidence (the known failure mode this
project must guard against specifically for Market Pulse, given its
documented thinner schema), so average calibration — which this design
does not assume anyway — would not have been enough to rely on
self-assessment alone. Validating citations and down-grading confidence in
code after generation catches this regardless of the model's own
self-assessment, and the pre-generation `SufficiencyGate` prevents the
worst case — a fabricated explanation with no grounding at all — from ever
reaching
generation.

### D. Single combined LLM call vs. separate hypothesis/recovery-recommendation calls

Considered, not rejected outright — left as the v1 default rather than a
hard requirement. One structured-output call producing both the
hypothesis and the recommended action minimizes LLM round-trips and cost;
a split into two calls (e.g., recommend an action only after a human has
confirmed the hypothesis) is a plausible v2 refinement if operational
experience shows the combined call under-performs, but is not adopted now
since approval/execution of any `recommended_actions[i]` is always a
separate, human-gated API call (`API_SPEC.md` §4.7) regardless of how
many LLM calls produced the recommendation — the two-call split would add
cost without changing the human-gating guarantee.

## Rationale

Every decision above optimizes for the same thing: **a hallucinated or
overconfident root-cause claim must be structurally hard to produce and
cheap to catch**, without adding orchestration complexity the problem
doesn't need. A deterministic state machine with a schema-constrained,
doubly-validated output is simpler to build, test, and audit than a
framework-driven agent with self-reported confidence, and it is the only
combination of the options considered that lets the design state, in code
rather than in a prompt, that a Market Pulse investigation can never reach
"high confidence" on evidence this thin.

## Consequences

**Positive:**
- The investigation flow is unit-testable: every state transition is a
  pure function over typed state, replayable from a stored `evidence_set`
  without re-calling an LLM (relevant to `TEST_STRATEGY.md`).
- Cost and latency are bounded and predictable: exactly one LLM call plus
  at most one retry per investigation, never an open-ended agent loop
  deciding for itself when it's "done."
- The evidence asymmetry between Air Quality and Market Pulse
  (`REPOSITORY_ANALYSIS.md`) is carried all the way into the output via the
  `richness` tag on each evidence item and the confidence-downgrade rule,
  rather than being smoothed over by the model.
- No dependency is added on a specific agent framework's release cadence
  or breaking changes; provider/model swaps (§6.1 of `AI_AGENT_DESIGN.md`)
  are isolated behind a thin internal interface.

**Negative / accepted trade-offs:**
- If a future phase genuinely needs dynamic, runtime-determined
  multi-system investigation (not just the two pipelines' own metadata and
  DataOps AI's own incident/runbook corpora), this custom state machine
  will need either significant extension or replacement by a framework —
  accepted as a known, explicitly-flagged limit of v1's scope rather than
  over-building for a need that doesn't exist yet.
- The deterministic `SufficiencyGate` and confidence-downgrade thresholds
  (§4.2–4.3 of `AI_AGENT_DESIGN.md`) are hand-specified per incident type
  and evidence `richness`, which means they must be revisited whenever a
  new `incident.type` is added — a maintenance cost a framework's generic
  "ask the model if it's confident" approach would not have, traded
  deliberately for the auditability and asymmetry-awareness gained above.
- Combining hypothesis and recovery-recommendation into a single LLM call
  (Alternative D) means a wrong hypothesis and its downstream recommended
  action are generated together; a human reviewing the output must
  evaluate both, rather than confirming the hypothesis first. Accepted for
  v1 given the human-approval gate is unconditional either way.

## Addendum (Phase 0.1 remediation, independent architecture review)

An independent architecture reviewer conditionally approved Phase 0
pending specific remediations. Three affect this ADR's subject matter
directly (full detail in `AI_AGENT_DESIGN.md`'s Phase 0.1 remediation
note and §2.6/§6.4/§9; this addendum records only the decision-level
consequences for this ADR):

1. **Review item 8 (AI execution limits)**: this ADR's state-machine
   decision (point 1) is extended with a new `AdmissionControl` state
   enforcing explicit, numbered concurrency/rate/cost/timeout ceilings
   (`AI_AGENT_DESIGN.md` §6.4) before any evidence gathering or LLM call —
   consistent with, not a reversal of, the original decision: it is one
   more deterministic gate in the same state machine, not a reason to
   reconsider Alternative A (framework). The reviewer also required an
   explicit statement that `confidence` is a heuristic signal, not a
   calibrated probability — this ADR's Alternative C above is revised
   accordingly (no "well-calibrated on average" assumption is made).
2. **Review item 6 (data sanitization)**: this ADR's claim that evidence is
   "whatever was actually sent to the prompt" (Alternatives B, C) now has
   an explicit precondition — those evidence fields must themselves have
   already passed qa-security-engineer's sanitization/allowlisting policy
   (`SECURITY.md`, in progress) before `EvidenceGathering` reads them.
   This ADR's citation-validation design is unaffected (it still validates
   *which* evidence was cited, not *whether* evidence content was safe to
   include) — sanitization is a new, separate precondition layered in
   front of it, not a change to how validation itself works.
3. **Product refinement (public demo isolation)**: this design's
   human-approval and no-execution-authority guarantees (Alternatives B,
   C; §4.3–4.4 of `AI_AGENT_DESIGN.md`) extend naturally to a public demo
   surface once that surface is restricted to serving cached, offline-
   generated investigation results rather than triggering live
   `HypothesisGeneration` calls (`AI_AGENT_DESIGN.md` §9) — no change to
   this ADR's core decisions was needed to support this; the $0-cost-budget
   configuration in item 1 above is the structural mechanism that makes it
   true regardless of any frontend/routing bug.

No alternative in this ADR was reconsidered or reversed by Phase 0.1 — all
three items were additive constraints layered onto the existing
decisions, which is itself informally supportive of the original
state-machine choice (Alternative A): a fixed set of deterministic gates
was straightforward to extend with new gates, exactly as argued.

## References

- `docs/AI_AGENT_DESIGN.md` — full investigation workflow, RAG design,
  structured output schema, hallucination-prevention mechanics, evaluation
  approach.
- `docs/SYSTEM_DESIGN.md` — three-plane architecture, plane boundary, and
  incident lifecycle invocation contract this ADR operates inside of.
- `docs/API_SPEC.md` — authoritative investigation-endpoint wire contract
  (§4.6), recovery-action endpoints (§4.7), and the full
  `lifecycle_state` transition table (§5) this ADR's output shape and
  human-gating claims conform to.
- `docs/DATA_MODEL.md` — `incident`, `incident_event`, `pipeline_run`,
  `pipeline_run_source_result` entities this design reads and writes.
- `docs/REPOSITORY_ANALYSIS.md` — the verified Air-Quality/Market-Pulse
  evidence-richness asymmetry this design is built to surface rather than
  hide.
