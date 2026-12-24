#!/usr/bin/env python3
"""Phase 4.2 retrieval ablation for REAL embeddings (text-embedding-3-small), run from cached vectors.

Never calls a provider. Needs a scratch database (NOT the evaluation-evidence database) with the
knowledge base loaded and the paid KB vectors applied, and a cache holding the query vectors.

  --plan   list the query texts (and instruction-guard-cleaned variants) that are not in the cache:
           these are exactly what the next live embedding step must buy. No scoring.
  --run    score every configuration on the TUNING sets only and print the pre-declared selection.

Tuning sets: development = eval/retrieval_cases.json, eval/dev2, eval/ret3/dev3;
             validation  = eval/retrieval_cases_heldout.json, eval/val2, eval/ret3/val3.
NEVER used here: eval/final (observed diagnostic), eval/final2 (spent), eval/ret3/final3 (frozen, scored once).

Pre-declared search space (<= 3 values per mechanism) and selection rule (written before any real-vector
tuning; the same rule is in docs/LIVE_EVAL_PLAN_42.md):
  hard constraints, per tuning set group, hybrid:  hit-rate@5 >= 0.90  AND  leakage == 0
  objective: maximise  (recall@5 + rejection over ALL must-reject cases) / 2 on the validation group,
             subject to dev-group rejection >= 0.90 and dev-group recall >= baseline recall - 0.03;
             ties -> fewer active mechanisms.
A configuration is "active" for each mechanism that differs from the baseline (= the Phase 4.1 defaults).
Run:  DATABASE_URL=<scratch> uv run python ../eval/ablation/ablate_real.py --plan | --run [--cache PATH]
"""

import argparse
import itertools
import json
import os
import sys
from pathlib import Path
from dataops_ai.data_plane.db import make_engine, make_session_factory
from dataops_ai.intelligence_plane.eval import harness
from dataops_ai.intelligence_plane.eval.embedding_cache import (
    CachedEmbedder,
    EmbeddingCache,
    apply_to_kb,
    holds_paid_evidence,
)
from dataops_ai.intelligence_plane.rag.query_guard import clean_query

ROOT = Path(__file__).resolve().parents[2]
DEV = [
    "eval/retrieval_cases.json",
    "eval/dev2/retrieval_cases.json",
    "eval/ret3/dev3/retrieval_cases.json",
]
VAL = [
    "eval/retrieval_cases_heldout.json",
    "eval/val2/retrieval_cases.json",
    "eval/ret3/val3/retrieval_cases.json",
]
SPACE = {
    "vector_min_score": [None, 0.22, 0.28],
    "corroborate_below": [0.0, 0.35, 0.45],
    "instruction_guard": [False, True],
    "min_history_slots": [0, 2],
    "max_history_slots": [None, 2],
    "fusion": ["rrf", "score"],
    "history_same_type_only": [False, True],
}
BASELINE = {
    "vector_min_score": None,
    "corroborate_below": 0.0,
    "instruction_guard": False,
    "min_history_slots": 0,
    "max_history_slots": None,
    "fusion": "rrf",
    "history_same_type_only": False,
}


def queries(paths):
    out = []
    for p in paths:
        out += [c["query"] for c in json.loads((ROOT / p).read_text())["cases"]]
    return out


def needed_texts(paths):
    need = set()
    for q in queries(paths):
        need.add(q)
        g = clean_query(q)
        if g.removed and g.text.strip():
            need.add(g.text)
    return need


def score(session, emb, paths, cfg):
    cfg = dict(cfg)
    guard = cfg.pop("instruction_guard")
    tot = {"recall": [], "rej": [0, 0], "hit": [], "leak": 0}
    for p in paths:
        r = harness.retrieval_benchmark(
            session,
            ROOT / p,
            ROOT / "eval/synthetic_history/history.json",
            emb,
            retrieve_kwargs=cfg,
            modes=("hybrid",),
            instruction_guard=guard,
        )
        pc = r["methods"]["hybrid"]["per_case"]
        for c in pc:
            if "rejected" in c:
                tot["rej"][1] += 1
                tot["rej"][0] += 1 if c["rejected"] else 0
            else:
                n = len(c["found"]) + len(c["missed"])
                tot["recall"].append(len(c["found"]) / n)
                tot["hit"].append(1.0 if c["found"] else 0.0)
        tot["leak"] += r["methods"]["hybrid"]["leakage"]
    f = lambda xs: round(sum(xs) / len(xs), 4) if xs else None
    return {
        "recall": f(tot["recall"]),
        "hit": f(tot["hit"]),
        "rej": round(tot["rej"][0] / tot["rej"][1], 4) if tot["rej"][1] else None,
        "leak": tot["leak"],
    }


def active(cfg):
    return sum(1 for k, v in cfg.items() if v != BASELINE[k])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument(
        "--cache", default=str(ROOT / "eval/live_results/evidence/paid_embeddings.local.json")
    )
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    cache = EmbeddingCache.load(Path(a.cache))
    emb = CachedEmbedder(cache)
    everything = needed_texts(DEV + VAL + ["eval/ret3/final3/retrieval_cases.json"])
    missing = sorted(t for t in everything if t not in cache.vectors)
    if a.plan:
        print(
            json.dumps(
                {
                    "texts_needed_total": len(everything),
                    "in_cache": len(everything) - len(missing),
                    "missing": len(missing),
                    "est_input_tokens": sum(-(-len(t) // 3) for t in missing),
                    "est_cost_usd": round(sum(-(-len(t) // 3) for t in missing) * 0.02 / 1e6, 6),
                    "texts": missing,
                },
                indent=1,
            )
        )
        return 0
    if not a.run:
        ap.error("--plan or --run")
    sf = make_session_factory(make_engine(os.environ["DATABASE_URL"]))
    with sf() as s:
        if holds_paid_evidence(s):
            sys.exit(
                "refusing: this database holds paid evaluation evidence; use a scratch database"
            )
        print("kb vectors:", apply_to_kb(s, cache), file=sys.stderr)
        tuning_missing = sorted(t for t in needed_texts(DEV + VAL) if t not in cache.vectors)
        if tuning_missing:
            sys.exit(
                f"{len(tuning_missing)} tuning query text(s) are not in the cache; run --plan and buy them first"
            )
        base = None
        rows = []
        keys = list(SPACE)
        for vals in itertools.product(*(SPACE[k] for k in keys)):
            cfg = dict(zip(keys, vals))
            d, v = score(s, emb, DEV, cfg), score(s, emb, VAL, cfg)
            rows.append({"config": cfg, "active": active(cfg), "dev": d, "val": v})
            if cfg == BASELINE:
                base = rows[-1]
    ok = [
        r
        for r in rows
        if r["dev"]["hit"] >= 0.90
        and r["val"]["hit"] >= 0.90
        and r["dev"]["leak"] + r["val"]["leak"] == 0
        and r["dev"]["rej"] >= 0.90
        and r["dev"]["recall"] >= base["dev"]["recall"] - 0.03
    ]
    ok.sort(key=lambda r: (-(r["val"]["recall"] + r["val"]["rej"]) / 2, r["active"]))
    result = {
        "baseline": base,
        "selected": ok[0] if ok else None,
        "n_configs": len(rows),
        "n_eligible": len(ok),
        "top5": ok[:5],
        "all": rows,
    }
    Path(a.out or ROOT / "eval/ablation/results_phase42.json").write_text(
        json.dumps(result, indent=1)
    )
    print(
        json.dumps(
            {k: result[k] for k in ("baseline", "selected", "n_configs", "n_eligible")}, indent=1
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
