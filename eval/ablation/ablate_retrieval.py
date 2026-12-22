#!/usr/bin/env python3
"""Phase 4.1 retrieval ablation (offline hashing embedder; a lexical proxy, says nothing about real embeddings).

Pre-declared search space (each mechanism has at most 3 values). Selection rule (also in eval/final2/criteria.json):
  hard constraints on the ORIGINAL development/validation sets: dev hybrid recall >= 0.80, MRR >= 0.60, rejection == 1.0;
                                                                 validation recall >= 0.75, rejection == 1.0
  objective: validation-v2 score = (hybrid recall@5 + irrelevant-query rejection) / 2; ties -> fewer active mechanisms.
dev2 is reported alongside (tuning set). The frozen final set v2 and the observed-diagnostic v1 final set are NEVER used here.
Run from backend/:  uv run python ../eval/ablation/ablate_retrieval.py
"""
import itertools, json, os, sys
from pathlib import Path
from dataops_ai.data_plane.db import make_engine, make_session_factory
from dataops_ai.intelligence_plane.eval import harness
from dataops_ai.intelligence_plane.providers.offline import OfflineEmbedder

ROOT = Path(__file__).resolve().parents[2]
SETS = {"dev": "eval/retrieval_cases.json", "val": "eval/retrieval_cases_heldout.json",
        "dev2": "eval/dev2/retrieval_cases.json", "val2": "eval/val2/retrieval_cases.json"}
SPACE = {
    "min_informative_terms": [0, 2, 3],
    "generic_df_ratio": [0.30, 0.50],     # only meaningful when the gate is on
    "min_score": [0.10, 0.15],
    "vector_rel_cut": [0.0, 0.5, 0.7],
    "type_boost": [1.0, 1.5, 2.5],
    "vector_weight": [1.0, 1.5],
}
BASELINE = {"min_informative_terms": 0, "generic_df_ratio": 0.30, "min_score": 0.15, "vector_rel_cut": 0.0, "type_boost": 1.0, "vector_weight": 1.0}
sf = make_session_factory(make_engine(os.environ["DATABASE_URL"]))
emb = OfflineEmbedder()

def run(name, cfg):
    cfg = dict(cfg); ms = cfg.pop("min_score")
    with sf() as s:
        r = harness.retrieval_benchmark(s, ROOT / SETS[name], ROOT / "eval/synthetic_history/history.json", emb,
                                        min_score=ms, retrieve_kwargs=cfg, modes=("hybrid",))
    h = r["methods"]["hybrid"]
    return {"recall": h["recall_at_k"], "mrr": h["mrr"], "rej": h["irrelevant_query_rejection"], "hit": h["hit_rate_at_k"], "leak": h["leakage"]}

def active(cfg):  # number of mechanisms switched on relative to the baseline
    n = sum(cfg[k] != BASELINE[k] for k in ("min_informative_terms", "min_score", "vector_rel_cut", "type_boost", "vector_weight"))
    return n

def ok(res):
    d, v = res["dev"], res["val"]
    return (d["recall"] >= 0.80 and d["mrr"] >= 0.60 and d["rej"] == 1.0 and v["recall"] >= 0.75 and v["rej"] == 1.0
            and all(res[k]["leak"] == 0 for k in res))

rows = []
keys = list(SPACE)
for vals in itertools.product(*SPACE.values()):
    cfg = dict(zip(keys, vals))
    if cfg["min_informative_terms"] == 0 and cfg["generic_df_ratio"] != 0.30:
        continue  # ratio is irrelevant when the gate is off
    res = {n: run(n, cfg) for n in SETS}
    rows.append({"cfg": cfg, "res": res, "val2_score": round((res["val2"]["recall"] + res["val2"]["rej"]) / 2, 4),
                 "dev2_score": round((res["dev2"]["recall"] + res["dev2"]["rej"]) / 2, 4), "constraints_ok": ok(res), "active": active(cfg)})
    print(len(rows), cfg, "val2", rows[-1]["val2_score"], "dev2", rows[-1]["dev2_score"], "ok" if rows[-1]["constraints_ok"] else "VIOLATES", file=sys.stderr, flush=True)
base = next(r for r in rows if r["cfg"] == BASELINE)
cands = [r for r in rows if r["constraints_ok"]]
cands.sort(key=lambda r: (-r["val2_score"], r["active"], -r["dev2_score"]))
out = {"baseline": base, "selected": cands[0] if cands else None, "top10": cands[:10], "n_configs": len(rows), "n_satisfying_constraints": len(cands)}
# single-mechanism ablations (each alone vs baseline) for transparency
singles = []
for k in ("min_informative_terms", "min_score", "vector_rel_cut", "type_boost", "vector_weight"):
    for v in SPACE[k]:
        if v == BASELINE[k]: continue
        cfg = dict(BASELINE); cfg[k] = v
        r = next((x for x in rows if x["cfg"] == cfg), None)
        if r: singles.append({"change": {k: v}, **{n: r["res"][n] for n in SETS}, "val2_score": r["val2_score"], "dev2_score": r["dev2_score"], "constraints_ok": r["constraints_ok"]})
out["single_mechanism_ablations"] = singles
Path(__file__).with_name("results_phase41.json").write_text(json.dumps(out, indent=1) + "\n")
print(json.dumps({"baseline_val2": base["val2_score"], "baseline_dev2": base["dev2_score"], "selected": out["selected"] and out["selected"]["cfg"],
                  "selected_val2": out["selected"] and out["selected"]["val2_score"], "selected_dev2": out["selected"] and out["selected"]["dev2_score"],
                  "n": len(rows), "ok": len(cands)}, indent=1))
