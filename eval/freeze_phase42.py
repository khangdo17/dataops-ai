#!/usr/bin/env python3
"""Writes eval/PHASE42_FREEZE.json: sha256 of every file that is frozen for the Phase 4.2 evaluation.
tests/unit/test_phase42_freeze.py fails if any of them changes. Run once, at the freeze commit."""
import hashlib, json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = [
    "eval/thresholds.json",
    "eval/gen3/final/cases.json", "eval/gen3/criteria.json", "eval/gen3/FREEZE.json",
    "eval/ret3/final3/retrieval_cases.json", "eval/ret3/criteria.json", "eval/ret3/FREEZE.json",
    "eval/final2/retrieval_cases.json", "eval/final2/criteria.json", "eval/final2/result_phase41.json",
    "eval/live_results/live-eval-1.json",
]
out = {"_comment": "Frozen BEFORE any Phase 4.2 evaluation. final2 and live-eval-1 are preserved as an observed diagnostic / measurement.",
       "sha256": {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in FILES}}
(ROOT / "eval/PHASE42_FREEZE.json").write_text(json.dumps(out, indent=1) + "\n")
print(json.dumps(out, indent=1))
