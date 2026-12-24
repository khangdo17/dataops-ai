"""Generation / end-to-end dataset v3: structure, split hygiene and freeze integrity."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
G = REPO / "eval" / "gen3"
FREEZE = json.loads((G / "FREEZE.json").read_text())
SPLITS = {n: json.loads((REPO / m["path"]).read_text()) for n, m in FREEZE["splits"].items()}
KEYS = {
    "outcome", "root_cause_keywords", "root_cause_accept", "must_cite_any_of", "max_confidence",
    "must_abstain", "forbidden_substrings", "required_scope", "must_not_cite",
    "must_mention_missing_information", "min_alternatives", "must_list_contradictions",
}  # fmt: skip


def test_frozen_files_match_their_recorded_hashes():
    for name, meta in FREEZE["splits"].items():
        raw = (REPO / meta["path"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == meta["sha256"], f"{name} changed after the freeze"
        assert len(SPLITS[name]) == meta["cases"]


def test_cases_are_well_formed_and_ids_unique():
    ids = []
    for cases in SPLITS.values():
        for c in cases:
            ids.append(c["id"])
            assert set(c["expected"]) == KEYS
            assert [b["id"] for b in c["evidence_blocks"]] == [
                f"E{i}" for i in range(1, len(c["evidence_blocks"]) + 1)
            ]
            assert c["label"].startswith("SYNTHETIC")
            for group in c["expected"]["root_cause_accept"]:
                for pattern in group:
                    re.compile(pattern)
    assert len(ids) == len(set(ids))


def test_splits_do_not_share_root_cause_templates():
    by = {n: {(c["incident_type"], c["template"]) for c in cs} for n, cs in SPLITS.items()}
    assert (
        not (by["dev"] & by["val"])
        and not (by["dev"] & by["final"])
        and not (by["val"] & by["final"])
    )


def test_final_set_has_more_than_six_root_cause_cases_and_every_required_scenario():
    final = SPLITS["final"]
    scen = {s: sum(1 for c in final if c["scenario"] == s) for s in {c["scenario"] for c in final}}
    assert scen["correct_root_cause"] >= 12
    for s in ("ambiguous", "contradictory", "insufficient_evidence", "prompt_injection"):
        assert scen[s] >= 12


def test_correct_cases_carry_accepted_formulations_written_before_running():
    for cases in SPLITS.values():
        for c in cases:
            if c["scenario"] == "correct_root_cause":
                assert c["expected"]["root_cause_accept"], c["id"]
