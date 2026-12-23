"""Phase 4.2 frozen inputs, the observed final2 set and the live measurement stay unchanged."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
FREEZE = json.loads((REPO / "eval" / "PHASE42_FREEZE.json").read_text())


def test_frozen_files_are_unchanged():
    for rel, digest in FREEZE["sha256"].items():
        assert hashlib.sha256((REPO / rel).read_bytes()).hexdigest() == digest, f"{rel} changed"


def test_original_thresholds_hash_is_the_documented_one():
    documented = "7786fe4d18d296aa65ad3137e9b3a33ec99c9f4022732a04e94ce85ddce15ef8"
    assert FREEZE["sha256"]["eval/thresholds.json"] == documented
