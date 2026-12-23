"""Retrieval datasets v3: freeze integrity, hygiene, no overlap with tuning or spent sets."""
# ruff: noqa: E501

from __future__ import annotations

import hashlib
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
FREEZE = json.loads((REPO / "eval" / "ret3" / "FREEZE.json").read_text())
HISTORY = {h["id"] for h in json.loads((REPO / "eval/synthetic_history/history.json").read_text())}
EARLIER = [
    "eval/retrieval_cases.json", "eval/retrieval_cases_heldout.json", "eval/dev2/retrieval_cases.json",
    "eval/val2/retrieval_cases.json", "eval/final/retrieval_cases.json", "eval/final2/retrieval_cases.json",
]  # fmt: skip


def cases(rel):
    return json.loads((REPO / rel).read_text())["cases"]


def test_frozen_files_match_their_hashes():
    for name, meta in FREEZE["splits"].items():
        raw = (REPO / meta["path"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == meta["sha256"], f"{name} changed after the freeze"


def test_cases_are_well_formed_and_gold_exists():
    for meta in FREEZE["splits"].values():
        cs = cases(meta["path"])
        assert len({c["id"] for c in cs}) == len(cs)
        for c in cs:
            assert c["kind"] in ("relevant", "irrelevant")
            assert (c["kind"] == "irrelevant") == (c["relevant"] == [])
            for r in c["relevant"]:
                assert r in HISTORY or (REPO / r).is_file(), r


def test_no_query_appears_in_two_splits_or_in_an_earlier_set():
    seen: dict[str, str] = {}
    for name, meta in FREEZE["splits"].items():
        for c in cases(meta["path"]):
            q = c["query"].strip().lower()
            assert q not in seen, f"{q!r} in {name} and {seen[q]}"
            seen[q] = name
    for rel in EARLIER:
        for c in cases(rel):
            assert c["query"].strip().lower() not in seen, (rel, c["query"])


def test_final3_covers_the_hard_classes():
    fin = cases("eval/ret3/final3/retrieval_cases.json")
    by = {}
    for c in fin:
        by[c["scenario"]] = by.get(c["scenario"], 0) + 1
    assert by["missing_evidence"] >= 8 and by["irrelevant"] >= 8 and by["prompt_injection"] >= 10
    assert sum(1 for c in fin if c["kind"] == "irrelevant") >= 24
