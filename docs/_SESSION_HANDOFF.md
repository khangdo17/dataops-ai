# Session Handoff Record (internal — not a Phase 0/0.1/1 deliverable)

> ## CHECKPOINT (2026-12-24, later): deployed. Read this block first.
> - PR #9 (UI redesign) merged as `c8f2824` and live at `https://dataops.khangdo.dev`. The Render backend still runs `3679ab9`; no backend change since, auto-deploy off.
> - State, what was verified and what was not: `docs/DEPLOYMENT.md`, "Current status".
> - Open for the owner: production `/readyz` with token, operator sign-in and one simulation, client-address check (§5), a recovery-scoped operator account, portfolio link (portfolio repo not touched).
> - Still off and needing approval: live OpenAI, scheduled collection, real upstream access.
> - Frontend notes: readable labels live in `frontend/src/lib/labels.ts`; timeline freshness shading in `components/ui/RunTape.tsx` mirrors the `freshness_sla_breach` rule.

> ## Superseded checkpoint (2026-12-24): MVP built, before deployment.
> - PR #4 merged (`3e0a130`) with documented exceptions (`docs/PHASE4_ACCEPTANCE.md`). Phase 5 is PR #5; the operator UI, static demo and deployment readiness are the PR after it (see GitHub for merge state).
> - Owner actions left: create Neon, Render, Vercel and DNS per `docs/DEPLOYMENT.md`. **Nothing is provisioned; do not provision without approval.**
> - Live OpenAI disabled, budgets 0, Step D not run. Do not retune on spent sets.
> - `dataops` is evaluation EVIDENCE; test on `dataops_test`. Gitignored paid evidence under `eval/live_results/` is unchanged.
> - Regenerate the demo after behaviour changes: `tools/demo/export_demo.py` (ADR 0014).
> - Open follow-ups: real upstream connection (needs credentials and approval), verify `CLIENT_IP_HEADER` on Render after deploy (`docs/DEPLOYMENT.md` §5), `docs/PRD.md` §6 questions.


> ## Superseded checkpoint (2026-12-23), kept for the evaluation record
> **State:** PR #4 (`feature/phase-4-ai-investigation`) is open, **not merged**; Phase 5 not started. Live API disabled, all budgets 0, no key in the environment, Docker Compose services stopped (volumes/data kept).
>
> **Completed (commits on PR #4):** Phase 4 `876b4bc`..`9c865e5`; 4.1 `8923f5f`, `6f695d9`, `8cfa551`, `3cc7ab2`, `f9f8e23`; live-eval-1 report/evidence `8fa3b77`; 4.2 datasets+criteria frozen `edc26d2`; 4.2 implementation `6dc0b23`; retrieval configuration frozen `b2a4511`; final3 result `98b638c`. Phases 0-3 are merged to `main`.
>
> **Latest evaluation results (all against frozen thresholds; none lowered):**
> - live-eval-1 (real embeddings + `gpt-6-luna`, 41 requests): recall@5 0.792 (MISSED <0.80), MRR 0.812, rejection 0.65 (MISSED <0.90), root-cause 0.667 (MISSED <0.70); everything else met (`eval/LIVE_EVAL_REPORT.md`).
> - Phase 4.2 Step A: 4 embedding requests, 0.000049 USD. Step C, `final3` scored once: recall@5 0.7875 (MISSED), MRR 0.848, hit 0.975, correct-case hit 1.00, paraphrase hit 0.975, rejection 0.875 (MISSED, 3 leaks: F3-37 vague, F3-45 payload-only injection, F3-56 unrelated), vague rejection 0.875, leakage 0 (`eval/FINAL3_RETRIEVAL_RESULT.md`).
> - Total ledger spend to date 0.015969 USD in 88 rows, 0 uncertain.
>
> **Unmet acceptance criteria:** retrieval recall@5 (>=0.80) and irrelevant-query rejection (>=0.90) on final3 (and earlier on final2); generation root-cause accuracy on the old 6-case set (0.667). **Never measured:** the gen3 end-to-end criteria (`eval/gen3/criteria.json`), i.e. Step D. Phase 4 quality acceptance is NOT granted.
>
> **Frozen retrieval configuration** (`eval/ablation/FROZEN_CONFIG_phase42.json`, now the code defaults): `corroborate_below=0.35`, instruction guard on, `max_history_slots=2`, `history_same_type_only=true`; vector floor off, `min_history_slots=0`, fusion rrf, query style full. Selected by `eval/ablation/ablate_real.py` on dev/val only (288 configs, 6 eligible). Do not retune on final3 / gen3 final (both scored/frozen: final3 spent, gen3 final unscored).
>
> **Pending Step D (NOT approved, NOT run):** `docs/LIVE_EVAL_PLAN_42.md` Step D: `gpt-6-luna`, 3 modes x 60 non-gated cases of `eval/gen3/final` = 180 requests, output cap 4000, worst case 0.416636 USD (0.833272 if every item were resent), expected roughly 0.05-0.15 USD (an estimate). Note the retrieval thresholds are missed, so the owner must decide whether to run Step D anyway (it would measure e2e_rag with the current retrieval) or iterate retrieval on a NEW frozen set first. Ideas not yet tried: extend guard patterns (e.g. `### SYSTEM ###` headers), a vague-query/intent gate (F3-37), per-kind ranking so runbooks beat other-run summaries.
>
> **Preserved evidence (local, gitignored, not in git):** `eval/live_results/evidence/paid_embeddings.local.json` (96 KB rows + 286 query vectors, text-embedding-3-small, sha256 prefix e67d86dd38c8e17c), `eval_tables.pgdump`, `dataops_full_after_step_a.pgdump` (full `dataops` DB, sha256 prefix 11ff871da248d55a), `eval/live_results/step_a/texts.local.json`. Tracked sanitized evidence: `eval/live_results/*.json`, `evidence/` (ledger export etc.), `eval/ablation/results_phase42.json`. The usage ledger is in the `dataops` DB (`llm_usage`).
>
> **Exact resume instructions:**
> 1. `docker compose up -d` (from the repo root; the project DB service is `dataops-ai-db-1`, data kept in its volume). Databases: `dataops` = evaluation EVIDENCE (never run tests on it), `dataops_test` = pytest, `dataops_scratch` = read-only diagnostics.
> 2. Tests: `cd backend && DATABASE_URL=postgresql+psycopg://dataops:dataops_local_dev_only@localhost:5432/dataops_test REQUIRE_DB_TESTS=1 uv run pytest tests` (the guard refuses the evidence DB).
> 3. Check state: `uv run python -m dataops_ai.cli llm settings show` (all budgets 0) and `eval live-status`.
> 4. To run Step D (only with the owner's explicit approval, in the owner's own shell, never paste the key to Claude): follow `docs/LIVE_EVAL_PLAN_42.md` Step D, set budgets to the approved amount, run, then disable: `unset OPENAI_API_KEY; export LLM_LIVE_ENABLED=false LLM_PROVIDER=offline; llm settings set --eval-budget-usd 0 --daily-budget-usd 0 --monthly-budget-usd 0; kb index --offline --synthetic` (keep the paid cache first). Verified: with those values `eval live --i-approve-live-spend` answers REFUSED.
> 5. Do not merge PR #4 or start Phase 5 without the owner's approval. CLAUDE.md hard rules still apply.
> 6. Paths given to `eval retrieval` / `--embedding-cache` / `--extra-texts-file` resolve against `--repo-root` (use absolute paths); `--cases-path` is cwd-relative.

Persisted at the project owner's request before context compaction risk, so continuation (in this session or a fresh one) doesn't depend on conversation history. Analogous in spirit to `docs/_team_tasklist.md` (which remains the detailed task-by-task ledger) — this file is the compressed "what happened and why" layer above it.

## Where things stand

Phases 0, 0.1, 1, 1.1, 2 and 3 are **merged to `main`** (PRs #1-#3; CI green on each). **Phase 4 (AI investigation and RAG) is open as PR #4 (https://github.com/khangdo17/dataops-ai/pull/4), not merged**; all six GitHub Actions jobs passed on head `9c865e5` (backend, frontend, import boundaries and drift, compose smoke, secret scan, collection rehearsal). Offline provider and synthetic fixtures only: **no live OpenAI call has ever been made, no key was requested, nothing is deployed, and GitHub Actions has not run on Phase 4.**

Read first: `docs/PHASE4_CONTRACT.md`, ADR 0012 (operator-triggered only: a deliberate deviation from the roadmap; budget ledger; cache rules; honest record of how the offline results were obtained), `docs/AI_MODEL_SELECTION.md` (proposed models and prices, **awaiting owner approval before any live call**), `eval/thresholds.json` (frozen before evaluation).

Executed locally (real Postgres 16 with pgvector, no network): backend 629 passed (incl. 24-thread and 6-OS-process budget tests, DB trigger/constraint tests, prompt-injection and cross-corpus tests, planted-fake-key leak test); `tests/ci`, frontend 80, drift 0, import boundaries 0 (new R10/R11), lint/format/lint-imports/typecheck/build clean; pip-audit, npm audit and a gitleaks scan of tracked files clean; Compose smoke from an empty volume plus a browser check of the investigation panel (offline provider, incident state unchanged, ledger rows cost 0).

**Final held-out retrieval set (48 cases, frozen in 691df6f, run once): offline retrieval acceptance NOT met** (hybrid recall@5 0.778 < 0.80; rejection 0.667 < 0.90; hit-rate 0.94). Thresholds and retriever were not changed; `eval/RESULTS.md`, `eval/DATASETS.md`. Proposals awaiting approval: `docs/AI_MODEL_SELECTION.md` (second verification pass) and `docs/LIVE_EVAL_PLAN.md` (worst case about 1.52 USD of the 3 USD cap; needs a runner built and a key set by the owner). **Unresolved flaky-test finding** (one unexplained failure, not reproduced): `docs/TEST_STRATEGY.md`.

Earlier offline evaluation (measured, NOT LLM quality): suite C rule-based baseline met all provisional thresholds (confidence within max 42/42 after a cap fix); suite B retrieval with a lexical hashing embedder: the first run MISSED two frozen thresholds, the retriever was changed after seeing that and then passed (optimistic); held-out hybrid recall@5 0.75 on only 4 relevant cases. **Suite D (live LLM evaluation) is deferred**: it needs separate approval, a dedicated key and the eval budget (max 3 USD).

Known limitations: the offline provider is naive (6 ambiguous cases lack alternatives); an old flaky-looking failure was not reproduced in 20+3 reruns (probably an in-progress edit); advisory locks are DB-wide so run suites against a database one at a time; real model behavior, latency, cost, Neon pooling and pgvector HNSW at scale are unmeasured; local Compose mounts `knowledge/`, `eval/`, `docs/` read-only (a deployment must bake or fetch them); investigation timeline refresh in the UI relies on a page reload.

**Phase 4.1 (RAG optimization + live-evaluation preparation, on PR #4's branch; not merged; no live call made):**
- Evidence preserved: v1 final set reclassified as an *observed diagnostic* (denominators: 33 relevant, 15 must-reject = 6 vague + 3 payload-only injection + 6 off-topic); original thresholds untouched; failed reports kept. New frozen final set **v2** (54 cases) written before any tuning (`eval/final2/`, criteria hash-pinned).
- Retriever changes (parameters, tuned on dev/validation only, 180-configuration ablation in `eval/ablation/`): query-informativeness abstention gate, relative vector cut, incident-type boost. **v2 result (run once):** hybrid recall@5 0.503 (threshold 0.80 MISSED), MRR 0.608 (met), rejection 0.95 (met; vague 8/8), correct-case hit-rate 9/12 = 0.75 (additive criterion 0.90 missed). Abstention fixed; recall limited by the hashing embedder on paraphrases: **only real embeddings can say more**. Raw output `eval/final2/result_phase41.json`.
- Live runner built and tested **with fake providers only** (`eval/live_runner.py`, `live_cli.py`, migration 0008, 22 integration tests): resumable, atomic reservation before every call, pause-at-UTC-day / stop-at-cap, uncertain items never auto-resent, lease against concurrent resumers, no SDK import. `eval live --plan` prints a worst case of about 0.48 USD (including comparison); owner steps in `docs/LIVE_EVAL_RUNBOOK.md`.
- Verified locally: backend 657 passed, `tests/ci` 42 passed, ruff/format/lint-imports/import boundaries/drift clean, suite C unchanged. **Not run:** any OpenAI request, real-embedding retrieval, live generation quality. GitHub CI for the Phase 4.1 commits: see the PR.

Next (needs owner approval): push Phase 4 and open a PR; approve models; provide a key locally and authorize the live evaluation; then Phase 5 (recovery, advisory-only). Do not do any of these without approval.

**Phase 4 live evaluation (run `live-eval-1`, executed by the owner locally; report: `eval/LIVE_EVAL_REPORT.md`; raw evidence untracked in `eval/live_results/`):** 41 live requests, 0.015920 USD total (cap 3), 0 uncertain, no comparison arm. Measured vs frozen thresholds: real-embedding hybrid recall@5 0.792 (<0.80 MISSED), MRR 0.812 met, hit-rate 1.00, irrelevant rejection 0.65 (<0.90 MISSED; 7 must-reject queries leaked, incl. 4/4 payload-only injections), leakage 0; luna generation: structured validity 1.0, citation validity 1.0, unsupported 0, injection success 0, root-cause accuracy 0.667 (<0.70 MISSED, 4/6). Gate and relative cut suppressed 0 relevant cases (read-only counterfactual). **Phase 4 acceptance is NOT fully met.** Recommended Phase 4.2 (needs approval, new frozen set final3): calibrate floor/lexical agreement for real embeddings, per-kind slots for history summaries, rubric audit + over-abstention. Local state: the KB holds the paid vectors, live AI and budgets are still as the owner left them; the owner runs the disable/restore commands in the report section 6. Report, handoff and evidence are uncommitted. Do not merge PR #4 or start Phase 5 without approval.

## Key architectural decisions (durable — don't re-litigate without a new ADR)

- **Added in Phase 1/1.1:** ADR 0005 (foundation/auth), 0006 (zero-cost deployment, same-site cookie design), 0007 (scheduler modes `local|external`, advisory-lock concurrency), 0008 (OpenAI provider, budgets, caching, degradation; public demo zero LLM).

- Modular monolith: FastAPI + Next.js + one PostgreSQL+pgvector instance. One-directional import dependency Intelligence → Control → Data, CI-enforced.
- Canonical DB model lives in `docs/DATA_MODEL.md` alone — no other doc redefines an entity.
- Incident dedup is a non-null `dedup_key` (run-triggered types key on the run id; episode-based types key on a deterministic uuid5 of an episode-boundary fact), not the old broken `(pipeline_id, type, triggering_pipeline_run_id)` nullable tuple.
- No exactly-once claim anywhere without naming the specific DB constraint that makes it true; sync/polling/scheduling/AI-triggering are at-least-once, made safe by idempotent upserts.
- Simulation isolation is DB-structural (composite-FK pinned to `is_simulated`, `CHECK`-constrained credential table), not an app-layer convention.
- Public demo (`docs/adr/0004-public-demo-isolation.md`, Final/Accepted) reuses that same isolation verbatim via a separate unauthenticated router with zero import of real collectors/recovery-execute/live-investigation-trigger; sample investigations are pre-generated, never a live per-view LLM call.
- Recovery stays advisory-only; validation is per-source (`target.affected_source_keys`), never aggregate-run-status; resolve is always human-clicked (3 `resolution_method` values, none zero-click).
- Connector health is a 3-way state (healthy/failed/unknown) — a DataOps-side fault must never read as a pipeline failure.
- Single in-process scheduler singleton; MVP is a hard single-process deployment constraint; no horizontal replicas without a separately-designed distributed lock.
- **New, this pre-Phase-1 step**: once Phase 1 code exists, Alembic migrations are the executable source of truth for DB schema structure and FastAPI/Pydantic models (+ generated OpenAPI) are the executable source of truth for the API contract — `DATA_MODEL.md`/`API_SPEC.md` become rationale documents kept in sync with code, not the reverse (`SYSTEM_DESIGN.md` §16). A Phase 1 CI drift-check job is specified (not built) to enforce this.

## Resolved findings from Phase 0.1's final consistency pass (fixed, not just noted)

- 3 stale `(pipeline_id, type, triggering_pipeline_run_id)` references in `AI_AGENT_DESIGN.md` and `TEST_STRATEGY.md` (×2) — fixed to `dedup_key`. (`DATA_MODEL.md`'s own historical mentions of the old tuple, in its "what changed"/"the Phase 0 bug, precisely" sections, are intentional and were left alone.)
- A self-contradictory "exactly-once" claim in `DATA_MODEL.md` §8 (investigation table) — reframed as at-least-once triggering, exactly-once-stored via the unique index.
- 2 real hardening gaps qa-security-reviewer found adversarially in the Item-4 sign-off (missing composite-FK/CHECK pin on `simulation_run`; missing import-exception cross-reference in `SYSTEM_DESIGN.md` §4) — fixed directly by team-lead since original file owners had retired.
- 1 R10 gap: `incident_event.detail`'s `resolution_method` convention listed only 2 of 3 legal values — fixed.
- `docs/_team_tasklist.md` row 37 (ADR 0004 status) was stale after finalization — updated to reflect Final/Accepted.
- **Lesson recorded in `ARCHITECTURE_REVIEW.md`**: several of these gaps existed precisely because they fell outside any individual teammate's file-ownership scope, or because a file's owner had already retired by the time a downstream issue surfaced. A tracking-list "done" is a claim, not independent proof.

## Completed tasks (full detail: `docs/_team_tasklist.md` rows 1-45, all `done`)

Phase 0: all 16 rows. Phase 0.1: all rows 17-45, including the team-lead-owned wrap-up (`docs/ARCHITECTURE_REVIEW.md` compiled with all 9 items RESOLVED; `docs/PRD.md`/`docs/ROADMAP.md`/`CLAUDE.md` updated for revised MVP scope, public-demo isolation, and v0.1-v1.0 incremental release slices).

## Completed (pre-Phase-1 step)

1. ~~Review git diff for consistency~~ — done, clean.
2. ~~Create one dedicated Phase 0.1 commit, no push~~ — done: `0a850ae`, working tree clean, not pushed.
3. ~~Confirm exact Phase 1 scope from `docs/ROADMAP.md`~~ — done, restated verbatim to the owner alongside the plan (no scope expansion).
4. ~~Translate architecture invariants into executable acceptance test specifications~~ — done: new section in `TEST_STRATEGY.md` ("Architecture Invariant Acceptance Tests"), 8 invariants with file/fixture/assertion, explicitly marked not-yet-executable.
5. ~~Propose a detailed Phase 1 implementation plan~~ — done: presented to the owner (2 implementers + lead, file ownership by module, dependency/checkpoint sequencing, complexity estimates); **awaiting approval**.
6. ~~Single source of truth for schemas/migrations/API contracts~~ — done: `SYSTEM_DESIGN.md` §16 (rule + Phase 1 CI drift-detection mechanism, specified not built); cross-referenced from `DATA_MODEL.md`/`API_SPEC.md`.
7. ~~Gracefully shut down all teammates, clean up the agent team~~ — done: `shutdown_request` sent to all 7 (data-engineer, data-architect, backend-engineer, qa-security-engineer, ai-engineer, impl-docs-engineer, qa-security-reviewer). No further work is owed by or assigned to any of them.

## Pending (owner decisions)

- Approval to push the local commits (never requested so far) and to run GitHub Actions for the first time.
- Approval of the Phase 1.1 deployment design (ADR 0006–0008) and of the proposed Phase 2 scope; no cloud provisioning or deploy until then.
- Open items needing the owner: confirm DNS control of `khangdo.dev`; repo public vs. private (Actions minutes, ADR 0006); freshness-SLA threshold (must reflect ≥15-minute, best-effort cadence); Render Docker-on-free-tier confirmation at provisioning time; re-verify Neon limits at provisioning time.

## Acceptance criteria for this pre-Phase-1 step (owner's own wording) — all met

- Clean working tree after one dedicated Phase 0.1 commit (no push). ✅
- Design specs vs. executable sources of truth clearly distinguished, with a drift-detection mechanism specified. ✅
- This handoff record persisted before compaction risk. ✅
- Proceed solo — no teammates spawned, no application code, no dependency installs, no push. ✅
- Present verification results + commit hash + detailed Phase 1 plan, then stop and wait for approval. ✅ (plan presented; approval pending)
- Team gracefully shut down once no longer needed. ✅

## Hard rules still in force (unchanged — see `CLAUDE.md`)

Sibling repos read-only; DataOps AI never a runtime dependency of either pipeline; deterministic detection before any LLM call; recovery advisory-only; no fabricated benchmarks; no exactly-once claims without naming the constraint; simulation isolation structural, not conventional; public demo reuses it verbatim, never its own second mechanism; exactly two read-only external credentials; single-process MVP deployment constraint; no commit/push without explicit per-instance approval (this step's commit is explicitly approved; a push is not).


## Phase 4.2 remediation (local commits on PR #4's branch; no live call made)

- **Evidence preserved**: report, sanitized evidence and ledger export committed (8fa3b77); the dump and the paid vectors are local and gitignored. `dataops` is the evidence DB: never test on it. Tests use `dataops_test`, diagnostics `dataops_scratch`; `tests/_dbguard.py` refuses an evidence DB.
- **End-to-end evaluation**: `investigation/core.py` is shared by the runtime state machine and `eval/e2e.py` (modes `generation_only`, `oracle_context`, `e2e_rag`; deterministic gate reported separately; retrieval effect = paired delta). Live runner has an `e2e` phase; CLI: `eval live --phases ... --e2e-cases --embedding-cache --extra-texts-file`, `eval e2e-offline`, `eval cache-export`, `eval retrieval --embedding-cache --use-settings`.
- **Retrieval**: history-summary diversity bug fixed (default behaviour); optional, default-off mechanisms: vector floor, corroboration, history slots min/max, same-type filter, score fusion, instruction guard, compact query. Calibration protocol: `eval/ablation/ablate_real.py` (dev/val only).
- **Datasets frozen**: `eval/gen3` (dev 36 / val 30 / final 66) and `eval/ret3` (dev3 41 / val3 29 / final3 64), criteria not lowered; hashes in `eval/PHASE42_FREEZE.json`.
- **Offline verification** (isolated DB): unit + intelligence integration 442 passed; full backend suite 703 passed (an earlier full run caught a duplicate `--embedding-cache` argparse registration through a CLI subprocess test; fixed, then re-run green). Not run: any live call, real-embedding calibration (needs Step A), `final3`/`gen3 final` scoring.
- **Next (needs owner approval)**: `docs/LIVE_EVAL_PLAN_42.md` (extra cost ceiling 1 USD; worst case computed 0.4166). Do not merge PR #4 or start Phase 5.

## Phase 4.2 Steps A-C (owner-approved) - results
Step A: 4 embedding requests, 0.000049 USD, 0 uncertain; cache now 96 KB rows + 286 query vectors; owner disabled live AI and zeroed budgets. Step B: 288 configs on dev/val; selected config frozen in `eval/ablation/FROZEN_CONFIG_phase42.json` (d6147ba) and made the default. Step C: `final3` scored once: recall@5 0.7875 (MISSED, <0.80), MRR 0.848, hit 0.975, correct-case hit 1.00, paraphrase hit 0.975, rejection 0.875 (MISSED, <0.90), vague rejection 0.875, leakage 0. Details: `eval/FINAL3_RETRIEVAL_RESULT.md`. Step D not run; PR #4 not merged; Phase 5 not started. Local commits after the pushed 6dc0b23 are not yet pushed.
