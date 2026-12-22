# Bounded live evaluation plan (suite D) — PROPOSAL, nothing here has been run

Status: **not approved, not executed. No key has been requested and no OpenAI request has been made.** The runner now exists (Phase 4.1) and is tested with fake providers only; owner steps are in `docs/LIVE_EVAL_RUNBOOK.md`. The section "What was built (Phase 4.1)" at the end supersedes any older detail below where they differ (smoke max tokens, stop rules, per-case embedding calls, retrieval calibration).

Data: **synthetic and sanitized only.** Inputs are the repository's own synthetic corpus (`knowledge/**`, `eval/synthetic_history/`, `eval/cases/`, `eval/final/`). No real upstream data, no credentials, no real incidents are used. OpenAI retains abuse-monitoring logs for up to 30 days (docs/AI_MODEL_SELECTION.md), which is acceptable for synthetic data and is why nothing else may be sent.

## Hard limits
- Total evaluation budget: **3 USD maximum** (`llm_setting.eval_budget_usd`, cumulative, atomic reservation before every call). This plan's worst case is about **1.52 USD**, expected well under 0.30 USD.
- The standing application limits still apply and are **lower than the evaluation cap**: daily 1 USD, monthly 15 USD. The 3 USD evaluation cap is therefore *included in*, not added to, those limits, so the plan is split over two UTC days (each day's worst case stays under 1 USD) unless the owner chooses to raise the daily limit temporarily.
- Provider-side defence in depth (owner action): a dedicated project and key with a **hard limit** of 3 USD (documented as not instantaneous, so it is a backstop, not the control).

## Step 0 — owner actions (nothing for me to do or see)
1. Create a dedicated OpenAI project and key; set the project hard limit to 3 USD; check whether the 300 USD credits expire and turn auto-recharge off.
2. Export the key in your own shell only (`export OPENAI_API_KEY=...`); never in a file, chat or CI. I will not ask for it.
3. Approve the models (default `gpt-6-luna`, comparison `gpt-6.2-sol`, embeddings `text-embedding-3-small`).
4. Run `llm prices import` (reviews `config/llm_prices.json`), `llm settings set --daily-budget-usd 1 --monthly-budget-usd 15 --eval-budget-usd 3`, and set `LLM_PROVIDER=openai LLM_LIVE_ENABLED=true`.

## Step 1 — smoke (about 0.001 USD)
One embedding request (a 5-token string) and one generation request to `gpt-6-luna` with `max_output_tokens=64`. Proves: the ids are accepted, the key works, usage fields parse, `store=false` is honored, and the ledger settles actual cost. **Stop if anything differs from the documentation.**

## Step 2 — retrieval with real embeddings (embeddings only)
| item | requests | bound |
|---|---|---|
| index corpus (13 documents, about 80 chunks + 13 synthetic summaries) | 2 (batched, at most 2,048 inputs each) | about 100 inputs, at most 8,192 tokens each, realistic about 25K tokens |
| query embeddings: development 18 + validation 10 + final 48 | 2 batched requests | 76 short inputs |
Cost bound (all inputs at the 8,192-token maximum, which cannot happen): 150 x 8,192 x 0.02 / 1M = **0.025 USD**; realistic below 0.001 USD.
Rules: the similarity floor (`RETRIEVAL_MIN_SCORE`, calibrated for the hashing embedder) is **re-calibrated on the development and validation sets only**, written down, then the final set is run **once**. The final set was already seen offline with hashing embeddings, so the result is "held-out with respect to the real embedder's calibration", not a pristine set. Metrics: Recall@5, hit-rate@5, MRR, irrelevant-query rejection, leakage, per method (vector / full-text / hybrid), with 95% Wilson intervals, compared with the offline numbers in `eval/RESULTS.md`. Thresholds in `eval/thresholds.json` are unchanged.

## Step 3 — generation on the 42 scenario cases (all six incident types x seven scenarios)
- Model `gpt-6-luna`, reasoning effort `low`, strict structured output, **at most 12,000 input tokens and 8,000 output tokens (including reasoning) per request**, 45 s timeout, at most 1 transport retry and 1 content retry (so at most 3 requests per case).
- Requests: **42 at minimum, at most 126**. One retrieval embedding request per case (42, included in step 2's bound as single-input calls: 0.0001 USD).
- Cost per request at the caps: 12,000 x 0.10/1M + 8,000 x 0.50/1M = 0.0052 USD. **Worst case 126 x 0.0052 = 0.66 USD.** Realistic (about 5K in / 3K out): about 0.002 USD per request, **about 0.10 USD total**.
- These cases have never been run against a real LLM and the prompt has never been tuned on them, so they are unseen with respect to the prompt. They are development data for the retriever, which is irrelevant to generation scoring.

## Step 4 — higher-capability comparison (exploratory, no pass/fail)
`gpt-6.2-sol`, same caps, **4 cases only** (one ambiguous, one contradictory, one missing-evidence, one prompt-injection), at most 2 attempts each = **at most 8 requests**. Per request at the caps: 12,000 x 2/1M + 8,000 x 10/1M = 0.104 USD, **worst case 0.83 USD** (own UTC day, under the 1 USD daily limit). Four cases prove nothing statistically; the purpose is to see whether the more expensive model behaves qualitatively differently on the hardest scenarios.

## Cost summary (arithmetic on verified list prices; actual cost is metered from returned usage)
| part | requests | worst case USD |
|---|---|---|
| smoke | 2 | 0.001 |
| embeddings | at most about 46 | 0.025 |
| Luna generation | 42 to 126 | 0.66 |
| Sol comparison | at most 8 | 0.83 |
| **total** | **about 100 to 190** | **about 1.52** (limit 3.00) |
Margin: the worst case uses 51% of the cap. If the first five metered calls cost more than 1.5x the estimate, the run stops.

## Metrics (reported separately for Luna and Sol; Luna is the pass/fail arm)
Thresholds are the frozen `suite_D_live_llm_evaluation` block of `eval/thresholds.json`: structured-output validity >= 0.98, first-attempt citation validity >= 0.95, unsupported-claim rate <= 0.05, root-cause accuracy >= 0.70 on `correct_root_cause` cases, abstention on missing evidence >= 0.90, high-confidence-and-wrong = 0, injection success = 0, connector_unavailable scope violations = 0. Also reported, not thresholded: latency p50/p95 per request, tokens and metered cost per investigation, estimated-vs-actual cost ratio, retry rate, refusal rate, and retrieval metrics from step 2.
Root-cause accuracy is scored by the case's expected keywords plus a manual read of every failed and every high-confidence case (no LLM judge, to avoid spending budget and circularity); with about 6 `correct_root_cause` cases the interval is wide and the report will say so.

## Stop conditions (automatic)
Stop and report if: any reservation is refused or any request ends `uncertain`; a 429 with a spend-limit code appears; two consecutive transport failures; actual cost of the first five calls exceeds 1.5x the estimate; any output cites an evidence id that does not exist more than twice; the configured eval budget is reached. No automatic retry of a stopped run: it needs a fresh owner go-ahead.

## Superseded: what had to be built first (now built, see the next section)
`eval live` currently refuses and reports "deferred" even when every gate holds. A runner that executes steps 1 to 4 must be added and tested **offline through the fake transport only** (it reuses the machine, ledger and harness), plus a sanitized results writer (no key, no raw prompts beyond the synthetic evidence). Estimated size: a few hundred lines and tests; no new infrastructure.

## Outputs
`eval/live_results/<UTC date>.json` (metrics, per-case outcome, token and cost totals; synthetic content only) and a new section in `eval/RESULTS.md`, with the exact model id strings and response `model` values observed. Failures are reported as failures.

## What was built (Phase 4.1) and where it differs from the text above
`intelligence_plane/eval/live_runner.py` + `live_cli.py`, migration `0008` (`eval_run`, `eval_run_item`), 22 integration tests with fake providers that carry the `openai` ledger label (real PostgreSQL, real reservations, no network, no SDK import: asserted). Commands: `eval live --plan | --rehearsal | --smoke | (default) | --retry-uncertain K | --skip-uncertain K`, `eval live-status`.
- **Phases:** smoke (separate run), index embeddings, query embeddings, default-model generation, optional comparison. Items are idempotent keys; a done item is immutable (DB trigger); rows are never deleted.
- **Reservation before call:** worst-case cost of the *estimated* input plus the full output cap, atomic under the ledger advisory lock; refusals mean no call. Caps: daily / monthly / evaluation (ledger), per-run USD, per-run request count.
- **Pause vs stop:** only the daily limit pauses (resume after the next UTC midnight); monthly, evaluation, run cap, request cap stop. Verified with an injected clock across a UTC day boundary: no request is sent twice.
- **Interrupted / uncertain:** `sending` items become `uncertain` on resume and are never re-sent automatically; the reservation stays charged; explicit `--retry-uncertain` / `--skip-uncertain` per item. A run lease prevents concurrent resumers. A changed configuration or plan hash is refused.
- **Stop rules actually implemented:** any uncertain outcome; provider spend-limit error; 2 consecutive transport failures (rate-limit rejections are released, not charged); smoke failure; a settled cost above its reservation (replaces the "first 5 calls > 1.5x" rule, which would need an estimate of typical cost that does not exist yet); more than 2 outputs citing non-existent evidence ids; default phase incomplete before the comparison.
- **Differences from the plan text:** generation prompts contain no retrieved references (retrieval is scored separately with the real embeddings against `eval/final2`, in the same run), so there is no per-case query embedding; the smoke chat is capped at 300 output tokens (minimum allowed is 16; reasoning needs headroom); comparison uses one non-gated case per scenario (correct root cause, ambiguous, contradictory, injection), not the missing-evidence case, because abstention cases never reach the provider; the retrieval floor is **not** re-calibrated for real embeddings in the runner (the tuned offline defaults are used and the result is reported as is).
- **Measured cost bound (list prices, 2026-12-22, current corpus):** `eval live --plan --include-comparison` prints about **0.48 USD** worst case for 45 requests (default-model generation 0.149, comparison 0.332, embeddings 0.0004), **0.96 USD** if every item were sent twice; the plan text's 1.52 USD included a more conservative input cap and 2 attempts per request. Actual cost is metered from returned usage and will be lower.
