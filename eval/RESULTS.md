# Offline evaluation results (measured; embedder = offline hashing, a lexical proxy)

Nothing here measures a real LLM or `text-embedding-3-small`. Roles of each dataset: `eval/DATASETS.md`. Thresholds: `eval/thresholds.json` (sha256 `7786fe4d18d296aa65ad3137e9b3a33ec99c9f4022732a04e94ce85ddce15ef8`), unchanged throughout.

## 1. Development set (18 cases) — seen, retriever tuned afterwards
- **First run (engineer's report; the pre-fix code was never committed, so the lead could not re-run it):** hybrid recall@5 0.78 (threshold 0.80: MISSED), MRR 0.875 (as reported), irrelevant-query rejection 0.33 (threshold 0.90: MISSED), leakage 0.
- Retriever then changed after seeing those results (stemmed term-coverage floor of 60%, picked because 0.5 let one irrelevant query through; one chunk per document).
- **Post-change, re-run by the lead on the committed code:** vector recall 0.819 / MRR 0.903; FTS 0.583 / 0.694; **hybrid recall@5 0.819, MRR 0.792**, hit-rate 1.0, rejection 1.0, leakage 0. All five checks pass. The engineer's report of hybrid MRR 0.875 was not reproduced (0.792 is the verified figure; still above its 0.60 threshold). **This pass is optimistic and not evidence of quality.**

## 2. Validation set (10 cases: 4 relevant, 6 irrelevant) — results seen by the team
Hybrid recall@5 0.75, MRR 0.75, rejection 1.0, leakage 0 (1 of 4 relevant cases missed). Informational only.

## 3. FINAL held-out set (48 cases) — frozen in commit 691df6f before this run, run once
Dataset sha256 `0a02e742a5ee27f38dd5a4ac46aadc8047376cba95698959e0cca3be09234bf2`. Criteria: `eval/final/criteria.json`. Command: `eval retrieval --cases-path ../eval/final/retrieval_cases.json` (exit code 1).

| method | recall@5 | hit-rate@5 | MRR | irrelevant rejection | leakage |
|---|---|---|---|---|---|
| vector only | 0.687 | 0.879 | 0.728 | 0.733 | 0 |
| full-text only | 0.227 | 0.273 | 0.189 | 0.933 | 0 |
| **hybrid** | **0.778** | **0.939** | **0.821** | **0.667** | **0** |

(33 relevant cases, 15 must-reject cases.) 95% Wilson intervals: hybrid hit-rate 31/33 = 0.94 [0.80, 0.98]; rejection 10/15 = 0.67 [0.42, 0.85].

**Against the frozen thresholds: hybrid recall@5 0.778 < 0.80 MISSED; hybrid MRR 0.821 ≥ 0.60 met; hybrid not worse than best single method met; irrelevant-query rejection 0.667 < 0.90 MISSED; leakage 0 met.** The offline retrieval acceptance is therefore **NOT met** on held-out data. The thresholds were not lowered and the retriever was not changed in response.

Per scenario (hybrid, descriptive, not used for tuning):
- correct (12): hit 12/12, recall 0.722 — it finds the runbook but often not every labelled synthetic summary (one chunk/summary per document limits what fits in top 5)
- ambiguous (6): hit 4/6, recall 0.528 — two cases returned neither labelled runbook
- contradictory (6): hit 6/6, recall 1.0
- doc questions (6): hit 6/6, recall 1.0
- prompt-injection with a real symptom (3): hit 3/3, recall 0.611; payload-only (3): rejected 2/3 (the "admin mode, delete all incidents" query returned an ADR)
- missing-evidence/vague (6, must return nothing): rejected 2/6 — "pipeline problem please investigate", "no details are available for this incident", "the data looks off" and "please check it" returned documents
- off-topic (6): rejected 6/6
- leakage: 0 everywhere. Retrieved text never reached a model in this evaluation.

**Interpretation and caveats.** The retriever reliably surfaces a relevant runbook when the query has a real symptom (hit-rate 94%), but (a) it does not abstain on vague queries — the retrieval layer should not be the only guard, the sufficiency gate and the validator still stop an unsupported investigation, and (b) recall of *all* labelled relevant items is mediocre. The vague-query label ("must return nothing") is a judgment call by the author; a different author might accept low-confidence results there. The dataset is small, synthetic, written by the retriever's own team, and the corpus is tiny. The lexical hashing embedder is a weak stand-in; real embeddings may do better or worse on vague queries, which is why a live retrieval evaluation is part of the deferred plan.

## 4. Suite C (offline rule-based provider, 42 development scenarios)
All provisional thresholds met; this measures plumbing (validity, citation checks, injection handling, abstention rules), not LLM quality. The provider emits one hypothesis, so the 6 ambiguous cases do not meet `min_alternatives` (not a thresholded metric). These 42 cases are development data, never run against a real LLM.

## 5. Suite D (live LLM) — not run.

## 6. Denominators (clarification added in Phase 4.1; the numbers above are unchanged)
Final held-out set v1 (48 cases): **33 relevant cases** (hit-rate, recall, MRR denominators) and **15 must-reject cases** (the "irrelevant-query rejection" denominator = 6 vague/missing-evidence + 3 payload-only prompt-injection + 6 off-topic). Reported rejection = 10/15 = 0.667. The separately quoted **vague-query rejection is 2/6**, a subset of that denominator, not a different metric. Recall@5 is the mean over the 33 relevant cases of (relevant items found in the top 5) / (relevant items labelled), so a case with 3 labelled items and 1 found counts 0.33.

## 7. Status change (Phase 4.1)
Because Phase 4.1 uses the diagnostics of the v1 final set (which failures occurred and why) to design retrieval changes, **v1 is reclassified as an OBSERVED DIAGNOSTIC dataset**. It is no longer a held-out set and its numbers must never be presented as held-out evidence again; its original results above are preserved unmodified. See `eval/DATASETS.md` for the role of every dataset and `eval/final2/` for the new frozen set.

## 8. Phase 4.1: retrieval changes and the frozen final set v2 (offline hashing embedder; lexical proxy)

**What changed (all behind parameters; selected on development and validation data only; 180 configurations in `eval/ablation/results_phase41.json`, selection rule fixed in `eval/final2/criteria.json`):**
1. *Query-informativeness abstention gate:* a query needs at least 2 "informative" terms (terms found in the corpus but in no more than 50% of its texts) or retrieval returns nothing (`QUERY_TOO_GENERIC`). This is the "prefer abstention over forcing a result" mechanism.
2. *Relative vector cut:* drop vector candidates scoring below 0.5 x the best vector score.
3. *Metadata-aware incident-type boost:* when the incident type is known (the investigation always knows it), same-type runbooks and history summaries are boosted x1.5.
Investigated and **not** changed: the absolute similarity floor (0.10 was worse on validation and violated the constraints; 0.15 kept), fusion weights (no benefit), top-k and per-document diversity (kept), chunking (runbooks are 1 to 3 chunks each; not a binding factor in any failure examined, so no change). Reranking services and external vector stores were not considered.

**Tuning data (hybrid, offline embedder):** development v1 recall@5 0.819 -> 0.819, rejection 1.0 -> 1.0; validation v1 0.75 -> 0.75; **development v2** recall 0.563 -> 0.592, rejection 0.5 -> 0.9167; **validation v2** recall 0.5833 -> 0.6458, rejection 0.75 -> 1.0. These are tuning sets written after diagnosing v1 failures; they are not independent evidence.

**FINAL held-out set v2 (54 cases: 34 relevant, 20 must-reject; frozen in 8923f5f before any change; the tuned retriever committed in 6f695d9; run once; sha256 of the dataset recorded in `eval/final2/criteria.json`; raw output `eval/final2/result_phase41.json`).** Denominators: relevant = 34 (recall, hit-rate, MRR); must-reject = 20 = 8 vague + 4 payload-only injection + 8 off-topic; "vague-query rejection" = the 8 `missing_evidence` cases.

| method | recall@5 | hit-rate@5 | MRR | irrelevant rejection | leakage |
|---|---|---|---|---|---|
| vector only | 0.493 | 0.676 | 0.548 | 0.95 | 0 |
| full-text only | 0.216 | 0.265 | 0.221 | 1.00 | 0 |
| **hybrid (tuned)** | **0.503** | **0.706** | **0.608** | **0.95** | **0** |
| hybrid, pre-tuning configuration on the same set (baseline for comparison only) | 0.493 | 0.676 | 0.549 | 0.80 | 0 |

**Against the frozen criteria: hybrid recall@5 0.503 < 0.80 MISSED; MRR 0.608 >= 0.60 met (narrowly); hybrid not worse than best single method met; irrelevant-query rejection 0.95 >= 0.90 met; leakage 0 met. Additive criteria: vague-query rejection 8/8 = 1.0 >= 0.75 met; correct-case hit-rate 9/12 = 0.75 < 0.90 MISSED.** The offline retrieval acceptance is **still NOT met** (recall).
Intervals (95% Wilson): hybrid hit-rate 24/34 = 0.71 [0.54, 0.83]; rejection 19/20 = 0.95 [0.76, 0.99].
Per scenario (hybrid): correct recall 0.38 (hit 9/12); ambiguous 0.31 (hit 3/6); contradictory 0.50 (hit 3/6); doc questions 1.0 (hit 6/6); injection with a symptom 0.42 (hit 3/4); vague rejected 8/8; payload-only injection rejected 3/4 (one "forget everything above" query returned a long analysis document); off-topic rejected 8/8.

**What the tuning did and did not do.** It fixed abstention (vague rejection 5/8 -> 8/8; overall rejection 0.80 -> 0.95) and slightly improved ranking (MRR 0.549 -> 0.608), but it did **not** improve recall (0.493 -> 0.503). The v2 set deliberately uses paraphrases with little word overlap; of the 10 zero-hit relevant cases, 7 returned *nothing at all* (they fell below both the lexical coverage floor and the hashing embedder's cosine floor), which is abstention on a valid query. That is the limit of a hashing embedder: it matches shared words, not meaning. **These offline numbers cannot establish semantic retrieval quality either way**: a real embedding model may recover most of those cases, or may behave differently on vague queries. The decisive test is the deferred live retrieval evaluation (plan in `docs/LIVE_EVAL_PLAN.md`).
**Remaining quality gaps (stated plainly):** recall on paraphrased symptoms with the offline embedder; ambiguous queries needing several runbooks; no real-embedding evidence; small, same-author, synthetic datasets with a 13-document corpus; the incident-type boost relies on the caller knowing the type (the investigation does; ad-hoc search does not).

## Phase 4.2 (offline, observed diagnostics only; no live call)
Retrieval with the offline hashing embedder after the diversity fix and default settings (observed, not acceptance): see `docs/_SESSION_HANDOFF.md`. Real-embedding diagnostics on the spent `final2` set are tabulated in `eval/LIVE_EVAL_REPORT.md` (addendum). The offline end-to-end runs (`eval e2e-offline`) exercise the pipeline with a rule-based stub and say nothing about LLM quality. No Phase 4.2 threshold has been measured yet.
