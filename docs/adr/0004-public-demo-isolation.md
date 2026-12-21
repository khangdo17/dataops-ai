# ADR 0004: Public Recruiter Demo vs. Private Operator Control Center — Isolation Boundary

## Status

**Final (Accepted).** Primary writer: qa-security-engineer (task #37,
Phase 0.1 product-refinement item). Architecture inputs incorporated
(recommending, not co-deciding, per the Phase 0.1 ownership rule):
data-architect's execution-boundary and demo-router architecture
(`SYSTEM_DESIGN.md` §12, §15 — tasks #26, #39), ai-engineer's demo
investigation-content design (`AI_AGENT_DESIGN.md` §9 — task #38), and
this document's own author's sanitization/retention policy
(`SECURITY.md` §6.1/§6.2 — task #31).

Item 4's simulation-isolation security review (#27) has closed: PASS,
confirmed adversarially by qa-security-reviewer — no path exists for the
simulation code path (which this ADR's public-demo isolation reuses
verbatim) to reach a real credential or invoke a real recovery operation.
Two non-blocking hardening gaps surfaced during that review (`simulation_
run.pipeline_id` lacking a DB-level pin to `is_simulated=true`, and
`SYSTEM_DESIGN.md` §4's module tree not listing `control_plane/
simulation/`'s import exception) were fixed directly in `DATA_MODEL.md`
§7.5 and `SYSTEM_DESIGN.md` §4 respectively — neither was an active
exploit path, both strengthen the structural guarantee this ADR depends
on. This ADR's safety argument is unchanged and confirmed, not revised.

## Context

The independent architecture reviewer's product-refinement requirement
(task-list acceptance criterion #9): DataOps AI must support **two
separate access experiences**, not one undifferentiated authenticated
app:

1. **Public recruiter demo** — no login required, synthetic or explicitly
   sanitized demonstration data, controlled failure simulation, recorded
   or deterministic sample AI investigations, no unrestricted LLM calls
   or access to production telemetry.
2. **Private operator control center** — authenticated access, real
   operational metadata, full incident investigation, recovery
   recommendations and approval.

This is a portfolio project (`docs/PRD.md`); the public demo exists
specifically so a recruiter/hiring manager can see the system working
without needing credentials, while the private side demonstrates the
actual operational tool. `docs/API_SPEC.md` §9 Q1 had left "does
`dataops.khangdo.dev` need a public, unauthenticated view" as an open
question, which this ADR now resolves: **yes**, but structurally
isolated rather than bolted onto the authenticated app via a permission
check.

Three prior Phase 0.1 deliverables converge on how to build this safely,
reused here rather than re-derived:

- **`SYSTEM_DESIGN.md` §12** (Item 4, simulation-isolation execution
  boundary): `control_plane/simulation` never imports
  `data_plane/collectors` (CI-enforced import-linter contract); recovery
  dispatch branches on `pipeline.is_simulated` *before* looking up a real
  action handler, and `mock_action.py` imports nothing from the real
  handlers; `is_simulated=true` is schema-incompatible with holding a
  real credential reference and propagates to every row type by at most
  one join. Three independent structural barriers, not one conventional
  flag check.
- **`SYSTEM_DESIGN.md` §15** (public-demo architecture boundary,
  data-architect's input to this ADR): the public demo does not need a
  new isolation mechanism — it reuses §12 directly, reading only
  `is_simulated=true` rows, behind a structurally separate, smaller,
  unauthenticated router (`api/routers/public_demo.py`) that imports
  neither `data_plane/collectors`, `control_plane/recovery`'s execute
  path, nor the live investigation-trigger entrypoint. Any recovery
  action shown in the demo is inert for two independent reasons: no auth
  path exists to reach a write-capable role at all, and `is_simulated`
  routes to `mock_action` regardless — the same "two independent
  barriers, not one" pattern as §12.4.
- **`AI_AGENT_DESIGN.md` §9** (demo investigation content, ai-engineer's
  input to this ADR): sample investigations are generated **once,
  offline, human-triggered** — a real `HypothesisGeneration` call at
  low/zero temperature against synthetic Failure Simulation Lab
  scenarios, validated through the real `CitationValidation` — then
  persisted and served statically. Zero LLM calls at view-time, ever,
  regardless of visitor count. Rejected: real-incident replay (cold-start
  problem, harder to sanitize) and live per-view temperature-0 reruns
  (still a costed call per view regardless of determinism).

**Dependency note (resolved)**: this ADR's entire safety argument rests
on §12's isolation mechanism holding. The `/validate` connector-poll gap
flagged during this document's drafting was confirmed closed: `API_SPEC.
md` §6 point 5.b now explicitly branches on `pipeline.is_simulated`
before any connector construction, reading simulation's already-written
synthetic rows instead. Item 4's full security review (#27) subsequently
passed with this fix confirmed in place, plus the two additional
hardening fixes noted in "Status" above. No open dependency remains.

## Decision

Build **two structurally separate access experiences** inside the same
modular monolith — no new deployable service, no second codebase:

### 1. Public recruiter demo (`api/routers/public_demo.py`)

- **No authentication.** No login, no session cookie, no `viewer` role
  needed or available.
- **Reads only `is_simulated=true` rows**, via the same tables and the
  same isolation mechanism as the Failure Simulation Lab (§12) — not a
  separate synthetic-data store. A visitor sees `pipeline`/`incident`/
  `pipeline_run` rows that are structurally indistinguishable, at the
  schema level, from any other simulated row — there is no "demo-only"
  data model to keep in sync with the real one.
- **A small, curated, pre-generated set of sample investigations**
  (ai-engineer's §9 design, adopted in full): 4–6 scenarios chosen to
  show the system's range (a confident Air Quality hypothesis, a
  high-uncertainty Market Pulse hypothesis demonstrating the
  confidence-capping behavior on the documented evidence asymmetry, and
  an `InsufficientEvidence` refusal case), generated once by an operator
  running the real investigation state machine against synthetic
  Failure Simulation Lab scenarios, then persisted and served statically.
  **No live simulation-triggering is exposed to anonymous visitors** —
  see "Alternatives considered" for why this is narrower than it could
  be.
- **No reachable route** to `POST /incidents/{id}/investigations`,
  `POST /simulation/runs`, `POST /recovery-actions/*`, or any endpoint
  under `control_plane/recovery`'s execute path — a 404/403 at the
  router level, not a hidden frontend button. This is a structural
  guarantee (no code path), matching the pattern `AI_AGENT_DESIGN.md`
  already uses elsewhere (§4.3 point 4, §4.4): the absence of a route is
  safer than a route with a permission check that must be remembered.
  Any recovery action visible in demo content is inert for two
  independent reasons (no auth path to a write-capable role at all, and
  `is_simulated` routes to `mock_action` even if somehow reached).
- **LLM cost is structurally bounded to zero at view-time.** The rolling
  cost budget (`AI_AGENT_DESIGN.md` §6.4) defaults to **$0** for the
  public-demo deployment specifically — even a hypothetical routing bug
  that wired a "generate" action into the public UI would hit
  `AdmissionControl`'s budget gate and degrade via the existing
  "Intelligence Plane disabled" path (§0.1), not silently succeed.
- **Visible, honest labeling**: every sample is badged as a recorded/
  simulated result (e.g. "Sample investigation — simulated incident,
  recorded output"), reusing the portfolio frontend's existing "Sample
  mode" convention (`REPOSITORY_ANALYSIS.md` §3) — never presented as a
  live system responding to the visitor in real time.

### 2. Private operator control center (existing authenticated app)

Unchanged by this ADR: `API_SPEC.md` §2's JWT + `viewer`/`operator`/
`admin` + `recovery:execute` scope model, full incident investigation,
AI-assisted root-cause analysis against real operational metadata, and
the complete propose → approve → execute → validate → audit recovery
workflow (`API_SPEC.md` §4.7/§5/§6, advisory-only per `SYSTEM_DESIGN.md`
§2). This ADR's only effect on the private side is confirming it is
**unreachable from the public router** (no shared code path, per §15)
and that the two experiences can evolve independently without the public
demo's existence constraining the private app's design.

### Constraints this decision retains (explicitly, per task brief)

- **Modular monolith**: one deployable backend, one deployable frontend —
  the public/private split is a router- and data-filtering-level
  separation inside the existing monolith, not a second service,
  consistent with `adr/0001-architecture.md`.
- **Read-only integration**: unaffected — the public demo never touches
  either upstream pipeline's real connector at all (it only reads
  `is_simulated=true` rows, which by construction never came from a real
  connector poll).
- **Deterministic-detection-first**: unaffected — demo incidents are
  created by the same Failure Simulation Lab mechanism real incidents'
  detection logic would classify, not a separate hand-authored shortcut.
- **Advisory-only recovery**: reinforced, not merely retained — the demo
  makes recovery actions doubly inert (no auth path + `is_simulated`
  routing) on top of the production advisory-only posture already in
  place for authenticated users.

### This ADR's own policy decisions

- **Rate limiting**: the public-demo router gets its own conservative
  per-IP rate limit (proposed default: 60 requests/minute, 1,000/day),
  independent of any limit on the authenticated API. Rationale: even
  though every read here is cheap (`is_simulated=true` rows only, no LLM
  call reachable), an unauthenticated router is still read-DB load an
  attacker or crawler could otherwise hit without bound; this is a
  defense-in-depth availability control, not a correctness requirement.
- **No session, no visitor analytics beyond aggregate counts.** The
  public demo must not set any tracking cookie or collect anything
  construable as visitor PII (no per-visitor IP logging beyond ephemeral
  rate-limit counters, no third-party analytics script added without
  explicit disclosure) — consistent with `SECURITY.md` §6's
  data-minimization posture, extended here to anonymous visitors who
  never consented to anything beyond viewing a public page.
- **Retention**: public-demo access logs (if any) follow the same 30-day
  raw-data default as `SECURITY.md` §6.2's other short-lived operational
  logs — these are infrastructure logs, not part of the sanitized
  incident/investigation corpus, and carry no long-term product value.
- **Reseeding the sample set is an authenticated, audited, admin-only
  internal action** (e.g. a CLI/internal-only endpoint, never reachable
  from the public router) — consistent with ai-engineer's §9 point 6
  ("a manual, deliberate operator action, never automatic").

## Alternatives considered

1. **Single authenticated-only app, no public demo.** Rejected: defeats
   the product's recruiter-facing purpose (`docs/PRD.md`) — a hiring
   manager who can't see the system without requesting credentials is a
   materially weaker portfolio artifact, and the reviewer's own
   acceptance criterion requires a public experience to exist.
2. **Public demo reads real (non-simulated) production telemetry,
   read-only.** Rejected: directly violates the reviewer's "no access to
   production telemetry" requirement; also reintroduces exactly the
   evidence-asymmetry/PII-adjacent concerns `SECURITY.md` §6 already
   treats carefully for authenticated use, now exposed to anonymous
   traffic with no audit trail of who viewed what.
3. **Live, per-view LLM re-runs at temperature 0** (same prompt,
   deterministic settings) instead of generated-once caching. Rejected
   per ai-engineer's §9 analysis: determinism does not imply zero cost —
   every view would still be a live, billed API call, which fails "no
   unrestricted LLM calls" under any reasonable reading, and scales cost
   with visitor count for a portfolio project with no revenue to offset
   it.
4. **A separate deployable service/subdomain for the public demo**
   (distinct codebase or process). Rejected: violates the modular-
   monolith constraint (`adr/0001-architecture.md`) for no corresponding
   benefit — a router-level and data-filtering-level separation inside
   the existing monolith achieves the same isolation (§12/§15) without a
   second deployable to operate, version, and keep consistent.
5. **Expose a live "trigger a failure scenario" button to anonymous
   visitors** (reusing `POST /simulation/runs`, which is already fully
   inert/synthetic per §12). Considered seriously, since it would make
   the demo feel more interactive, and rejected for this ADR's v1: even
   though the resulting incident would be provably harmless (same
   isolation guarantees as the Failure Simulation Lab), a live
   investigation for a visitor-triggered scenario would either require a
   fresh LLM call per trigger (violating the "zero LLM calls at
   view-time" requirement this ADR adopts from ai-engineer's §9) or a
   confusing mismatch between a visitor's freshly-created incident and a
   pre-recorded investigation for a different incident ID. **Narrower,
   adopted decision**: the demo exposes a fixed menu of pre-generated
   scenarios a visitor can browse and a client-side-only "replay this
   investigation's reasoning trace" presentation (unfolding the already-
   fetched, already-stored `reasoning_trace` array, §3) for an
   interactive feel with zero additional backend write or LLM call.
   Revisit a live trigger only if a future iteration specifically needs
   it and is willing to accept a per-trigger cost/latency budget — not
   decided here.
6. **Real-incident replay** (sanitized transcripts of actual past
   investigations) instead of synthetic fixtures. Rejected per
   ai-engineer's §9: cold-start problem (no real incidents exist at
   MVP launch), harder sanitization bar than synthetic data (a redaction
   pass on real data can miss something; synthetic data has nothing
   sensitive to begin with, by construction), and a higher maintenance
   burden (a real transcript needs re-review on every schema/prompt
   change to stay accurate).

## Consequences

**Positive:**
- The portfolio's recruiter-facing goal is met without any compromise to
  the private system's security posture — the public demo adds zero new
  isolation mechanism to reason about (reuses §12 verbatim) and zero new
  attack surface with real consequences (no reachable route to any
  state-changing or cost-incurring endpoint).
- LLM cost for the public demo is provably zero at view-time, regardless
  of traffic — important for a project with no revenue to absorb
  unbounded LLM spend from anonymous visitors.
- The "two independent barriers" design pattern established in §12 for
  simulation isolation is directly reused rather than re-invented for a
  second purpose, keeping the codebase's structural-guarantee count small
  and auditable (a goal of this whole Phase 0.1 remediation pass).

**Negative / accepted trade-offs:**
- Two routers (`public_demo.py` and the authenticated API) must be kept
  conceptually separate going forward — a future contributor adding a
  new authenticated endpoint must remember not to accidentally expose an
  equivalent on the public router; mitigated by the "no shared import"
  structural pattern (§15) rather than relying on that discipline alone.
- The demo's sample set is static between deliberate reseeds — it will
  not reflect schema/prompt changes until an operator manually
  regenerates it (§9 point 6); this is an accepted staleness trade-off
  in exchange for the zero-cost, zero-live-call guarantee.
- Visitors cannot trigger a live scenario (alternative 5, rejected for
  v1) — a deliberately narrower, less flashy demo than technically
  possible, traded for a strictly simpler safety argument.

## Open questions

1. Whether to add visible aggregate analytics (e.g. "N investigations
   demonstrated so far") to the public demo — a product/polish decision
   for the project owner, not a security question, as long as it stays
   aggregate-only per this ADR's data-minimization policy above.
2. Exact scenario selection for the 4–6 sample investigations (which
   specific Failure Simulation Lab scenarios best showcase the system) —
   a content decision for whoever builds this, informed by ai-engineer's
   §9 criteria (range across confidence levels and the evidence-asymmetry
   demonstration) but not fixed here.
3. ~~This ADR must be re-confirmed once Item 4's security review (#27)
   fully closes.~~ **Resolved**: #27 passed (qa-security-reviewer, PASS
   verdict, no credential/recovery-path exploit found), the `/validate`
   gap was confirmed closed, and two additional hardening gaps found
   during that review were fixed (see "Status"). This ADR's safety
   argument stands as confirmed.

## References

- `docs/SYSTEM_DESIGN.md` §12 (simulation-isolation execution boundary),
  §15 (public-demo architecture boundary).
- `docs/AI_AGENT_DESIGN.md` §9 (demo investigation-content design), §6.4
  (AI execution limits / cost budget).
- `docs/SECURITY.md` §6.1/§6.2 (sanitization/allowlisting policy and
  retention defaults, extended here to public-demo logs), §5.1 (Item 7
  recovery-validation consistency, relevant to the `/validate` gap noted
  above).
- `docs/API_SPEC.md` §9 Q1 (the open question this ADR resolves), §4.8
  (Failure Simulation Lab), §6 (recovery execution boundaries).
- `docs/REPOSITORY_ANALYSIS.md` §3 (existing portfolio frontend "Sample
  mode" convention, reused here rather than inventing new UI language).
- `docs/_team_tasklist.md` Phase 0.1 section, acceptance criterion #9.
