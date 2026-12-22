# Evaluation datasets and their roles

| Role | Files | Status |
|---|---|---|
| **Development** (seen; the retriever and the cap were tuned/fixed after looking at these) | `eval/retrieval_cases.json` (18), `eval/cases/*.json` (42 investigation scenarios) | Regression only. Not evidence of generalization. |
| **Validation** (written after the retriever change, 4 relevant + 6 irrelevant) | `eval/retrieval_cases_heldout.json` | Its results have been seen by the team, so it is **not** held-out any more. Informational. |
| **Final held-out** (48 cases, written before being run, frozen) | `eval/final/retrieval_cases.json`, criteria in `eval/final/criteria.json` | Single run; result in `eval/RESULTS.md`. Never tune on it. |
| **Live evaluation** (deferred) | Plan in `docs/LIVE_EVAL_PLAN.md` | Not run. Needs owner approval and a key. |

All data is synthetic and labelled; none comes from real upstream systems. The 42 investigation cases have never been run against a real LLM, and the investigation prompt has never been tuned on them, so they remain unseen from a prompt-tuning point of view.

## Honest history of the retrieval benchmark (see `eval/RESULTS.md`)
The first run of the 18 development cases **missed** two frozen thresholds (hybrid recall@5 0.78 vs 0.80, irrelevant-query rejection 0.33 vs 0.90). The retriever (stemmed term-coverage floor of 60 percent for full-text matching, one chunk per document) was then changed **after observing those results on the same cases**, and the 0.6 floor was picked because 0.5 let one specific irrelevant query through. Passing the development set afterwards is therefore not evidence of quality. The pre-fix code was never committed, so the first-run numbers are the engineer's report, not something the lead could re-run.
