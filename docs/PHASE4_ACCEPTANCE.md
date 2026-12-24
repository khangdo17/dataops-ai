# Phase 4 MVP acceptance with exceptions

Owner decision, 2026-12-24: PR #4 is accepted **for MVP purposes only**. This is not AI quality
acceptance. No threshold was lowered, no frozen dataset was changed, and no further calibration or
live run is planned for this release.

| Criterion | Required | Measured | Status |
|---|---|---|---|
| Retrieval recall@5 (`final3`) | >= 0.80 | 0.7875 | **Missed** |
| Irrelevant-query rejection (`final3`) | >= 0.90 | 0.875 | **Missed** |
| Root-cause accuracy (old 6-case set, live-eval-1) | >= 0.70 | 0.667 | **Missed** |
| End-to-end live generation (`gen3`, Step D) | `eval/gen3/criteria.json` | not run | **Not measured** |

Sources: `eval/FINAL3_RETRIEVAL_RESULT.md`, `eval/LIVE_EVAL_REPORT.md`.

Consequences for the release:

- Live OpenAI stays disabled by default (`LLM_LIVE_ENABLED=false`, budgets 0).
- The public demo shows recorded, labelled investigation results and makes no LLM call.
- Three known leaks remain (a vague query, a payload-only injection, an unrelated query). Retrieved
  text stays untrusted, and stored hypotheses must cite evidence ids that exist.
- Nothing may be described as validated AI root-cause analysis.
