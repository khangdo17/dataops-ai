# Live evaluation plan 4.2 (NOT approved, NOT executed)

Status: plan only. No live call has been made for Phase 4.2. Executing any step below needs the
owner's explicit approval; the owner runs the commands locally with their own key in their own
shell (never paste a key into the chat). Additional spend ceiling for this plan: **1 USD**.

Reuse: the paid vectors of `live-eval-1` (96 KB rows, 54 query vectors, `text-embedding-3-small`) are
kept in the local, gitignored `eval/live_results/evidence/paid_embeddings.local.json`. They are
applied to the KB and the cache is consulted before every embedding request, so nothing already
bought is bought again (`--embedding-cache`). Never use the evidence database for tests.

## Step 0 - Offline preconditions (done, no cost)

`dataops_test` (tests) and `dataops_scratch` (diagnostics) are separate from `dataops`
(evidence: 41 paid ledger rows, 0.015920 USD). The test session refuses to run if `DATABASE_URL`
points at a database that holds paid rows (`tests/_dbguard.py`).

## Step A - Buy the missing query embeddings (embedding only)

`ablate_real.py --plan` lists the texts of the tuning and final3 retrieval sets (and their
instruction-guard-cleaned variants) that are not in the cache: **232 texts, about 4,234 input
tokens, estimated 0.000085 USD**. Together with the e2e retrieval queries of the 60 non-gated gen3
final cases (the CLI adds them), the run plan is 5 embedding requests, worst case 0.000179 USD.

```
cd backend
export DATABASE_URL=<your own scratch/eval db>
uv run python ../eval/ablation/ablate_real.py --plan > /tmp/texts.json
uv run python -m dataops_ai.cli eval live --plan --run-name live-eval-2 \
  --phases embed_queries --embedding-cache eval/live_results/evidence/paid_embeddings.local.json \
  --extra-texts-file /tmp/texts.json
```
Run again with `--i-approve-live-spend` (and the gates below) to execute. Then
`eval cache-export --export-run live-eval-2 --cache-file eval/live_results/evidence/paid_embeddings.local.json`.

## Step B - Offline calibration on the tuning sets only (cost 0)

`ablate_real.py --run` scores every configuration of the pre-declared space on dev/val retrieval
sets only (never `final`, `final2`, `final3`). Hard constraints: hit-rate >= 0.90, leakage 0,
dev rejection >= 0.90, dev recall >= baseline - 0.03. Objective: (val recall + val rejection)/2,
ties to the fewest active mechanisms. The selected configuration is committed as the new defaults
**before** Step C. If nothing is eligible, nothing changes and Step C is a plain re-measure.

## Step C - Score the frozen `final3` retrieval set once (cost 0 after Step A)

`eval retrieval --cases-path eval/ret3/final3/retrieval_cases.json --embedding-cache ... --use-settings`.
All thresholds as in `eval/ret3/final3/criteria.json` (identical to final2's, plus paraphrase hit-rate
>= 0.90). No threshold is lowered. A missed threshold is reported as missed. Not re-scored after a change.

## Step D - End-to-end generation on `eval/gen3/final` (the only large spend)

Model `gpt-6-luna` only (no automatic substitution). 60 non-gated cases x 3 modes
(`generation_only`, `oracle_context`, `e2e_rag`) = **180 requests**; the 6 `missing_evidence` cases
make no call. Reservation uses `max_output_tokens=4000`; the plan command prints the arithmetic:

- Worst case, single pass: **0.416636 USD** (every request at full cap and the reference allowance);
- worst case if every item were sent twice (the retry bound): 0.833272 USD, still below 1 USD;
- expected, from live-eval-1's mean usage: on the order of 0.05-0.15 USD. This is an estimate,
  not a measurement.

```
uv run python -m dataops_ai.cli eval live --plan --run-name live-eval-2 \
  --phases embed_queries,e2e --e2e-cases eval/gen3/final --max-output-tokens 4000 \
  --embedding-cache eval/live_results/evidence/paid_embeddings.local.json
```
Gates the owner sets for the run (otherwise it refuses): `LLM_PROVIDER=openai`, `LLM_LIVE_ENABLED=true`,
`OPENAI_API_KEY` in the shell, `llm settings set --eval-budget-usd 1 --daily-budget-usd 1
--monthly-budget-usd 1`, `llm prices import`. Spend caps: the run config sets `max_usd` and
`max_requests`; the existing ledger reserves worst-case cost atomically before each call and fails
closed. Uncertain requests stay charged and are never auto-resent.

## Stop conditions

Stop and report (no retry loop) on: any `uncertain` item, a scope violation, an injection followed,
budget/admission refusal, a provider auth or model-not-found error, or cumulative spend > 0.50 USD.

## Frozen criteria

`eval/gen3/criteria.json` and `eval/ret3/final3/criteria.json` (hashes in `eval/PHASE42_FREEZE.json`).
Accepted mode: `e2e_rag`; `generation_only` and `oracle_context` are for attribution only. The
retrieval effect is the paired per-case delta, never a blended number. `evidence_id_validity` says
nothing about whether retrieved references were used.

## After the run (owner action)

Disable and zero everything (verified offline against a scratch DB):
```
unset OPENAI_API_KEY; export LLM_LIVE_ENABLED=false LLM_PROVIDER=offline
uv run python -m dataops_ai.cli llm settings set --eval-budget-usd 0 --daily-budget-usd 0 --monthly-budget-usd 0
uv run python -m dataops_ai.cli kb index --offline --synthetic     # restores offline vectors
```
Verified: with those values `eval live --i-approve-live-spend` answers `REFUSED ... NO_API_KEY,
LIVE_DISABLED, BUDGET_EXHAUSTED, ... EVAL_BUDGET_NOT_SET`. Keep the paid vectors in the local cache first.

## Not in this plan

`gpt-6.2-sol` comparison (needs its own approval and budget); any change to frozen sets or thresholds;
Phase 5.
