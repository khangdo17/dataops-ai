# Evaluation datasets and their roles

| Role | Files | Status |
|---|---|---|
| **Development** (seen; the retriever and the cap were tuned/fixed after looking at these) | `eval/retrieval_cases.json` (18), `eval/cases/*.json` (42 investigation scenarios) | Regression only. Not evidence of generalization. |
| **Validation** (written after the retriever change, 4 relevant + 6 irrelevant) | `eval/retrieval_cases_heldout.json` | Its results have been seen by the team, so it is **not** held-out any more. Informational. |
| **Observed diagnostic** (the former final set v1: 48 cases; its failures informed Phase 4.1 design) | `eval/final/retrieval_cases.json`, criteria `eval/final/criteria.json` | Original result preserved in `eval/RESULTS.md` (thresholds NOT met). No longer held-out. |
| **Development v2 / validation v2** (written in Phase 4.1 after diagnosing v1; tuning and selection are allowed) | `eval/dev2/`, `eval/val2/` | Tuning data. Not independent evidence. |
| **Final held-out v2** (54 cases; frozen in git before any Phase 4.1 retrieval change) | `eval/final2/retrieval_cases.json`, criteria `eval/final2/criteria.json` | Single run after tuning. Never tune on it. |
| **Live evaluation** (deferred) | Plan in `docs/LIVE_EVAL_PLAN.md` | Not run. Needs owner approval and a key. |

All data is synthetic and labelled; none comes from real upstream systems. The 42 investigation cases have never been run against a real LLM, and the investigation prompt has never been tuned on them, so they remain unseen from a prompt-tuning point of view.

## Honest history of the retrieval benchmark (see `eval/RESULTS.md`)
The first run of the 18 development cases **missed** two frozen thresholds (hybrid recall@5 0.78 vs 0.80, irrelevant-query rejection 0.33 vs 0.90). The retriever (stemmed term-coverage floor of 60 percent for full-text matching, one chunk per document) was then changed **after observing those results on the same cases**, and the 0.6 floor was picked because 0.5 let one specific irrelevant query through. Passing the development set afterwards is therefore not evidence of quality. The pre-fix code was never committed, so the first-run numbers are the engineer's report, not something the lead could re-run.

## Phase 4.2 datasets (frozen before any Phase 4.2 evaluation; hashes in `eval/PHASE42_FREEZE.json`)
- `eval/gen3/{dev,val,final}`: end-to-end generation cases (36 / 30 / 66), split by root-cause template; criteria in `eval/gen3/criteria.json`; rubric audit in `eval/RUBRIC_AUDIT.md`.
- `eval/ret3/{dev3,val3,final3}`: retrieval cases (41 / 29 / 64; final3 = 40 relevant + 24 must-reject), no query shared with any other split or earlier set (unit-tested); criteria in `eval/ret3/final3/criteria.json`.
- `eval/final2` is an **observed diagnostic** set (spent by live-eval-1) and is never used for selection. `final3` and `gen3/final` are scored once.
