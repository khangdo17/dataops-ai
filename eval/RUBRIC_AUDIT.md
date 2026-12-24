# Root-cause rubric audit (Phase 4.2)

Scope: why `live-eval-1` reported root-cause accuracy 0.667 (4/6, threshold 0.70), and what changed.
The original result is **preserved, not rescored**: `eval/live_results/live-eval-1.json` and
`eval/LIVE_EVAL_REPORT.md` are unchanged and hashed in `eval/PHASE42_FREEZE.json`.

## Findings on rubric v1 (Phase 4)

- v1 passes a case when ANY expected keyword/phrase appears **anywhere in the whole JSON output**
  (hypotheses, evidence summaries, recommended actions, abstention text).
  - It can pass for the wrong reason (a keyword inside a recommended action or in quoted evidence).
  - It can fail a correct answer that uses a different formulation. The live report's failure
    analysis found one such near-miss: the expected phrase "new status" against a model that wrote
    "new or unhandled status".
- Six `correct_root_cause` cases is far too few: one case moves the score by 0.167, and the
  threshold (0.70) sits between 4/6 and 5/6. A one-case change flips pass/fail, so the live result
  says "close to the bar", not "below it" with any confidence.
- Nothing in v1 distinguishes a wrong cause from an over-abstention.

## Rubric v2 (defined and frozen BEFORE any gen3 run)

- Each `correct_root_cause` case carries `expected.root_cause_accept`: a list of accepted
  formulations. A formulation is a list of regular expressions that must ALL match; the case passes
  when ANY formulation matches.
- Matching text = hypothesis `statement` + `confidence_basis` only. Recommended actions, evidence
  summaries and abstention text do not count.
- Formulations were written from the incident's root-cause template, not from any model output, and
  include the paraphrases a correct answer can reasonably use.
- v1 is still computed and reported next to v2 (`root_cause_accuracy_v1`, `..._v2`); neither
  replaces the other, and v1 scores of earlier runs stay as recorded.
- Over-abstention (a case that should be answered but the model abstained) is reported as its own
  rate with a frozen ceiling (0.15); it is never scored as a wrong root cause and never relaxes the
  sufficiency gate or any safety check.

## Dataset (`eval/gen3`)

| split | cases | use |
|---|---|---|
| dev | 36 | prompt/rubric debugging (offline only so far) |
| val | 30 | validation of the above |
| final | 66 | scored once, end to end; 12 each of correct_root_cause, ambiguous, contradictory, insufficient_evidence, prompt_injection, plus 6 missing_evidence (deterministic gate, no provider call) |

Split by root-cause template (4 per incident type: 1 dev, 1 val, 2 final), so the final set
contains no template that was used for tuning. Hashes are in `eval/gen3/FREEZE.json`.

## What this does not establish

- Same author wrote the cases, the formulations and the criteria. 12 cases per scenario still gives
  wide intervals (a 0.70 threshold with n=12 has a roughly ±0.25 half-width).
- With the offline rule-based provider the e2e path runs and scores, but root-cause scores there
  (v2 0.0–0.33) measure the stub, not an LLM. No live generation has been run on gen3.
