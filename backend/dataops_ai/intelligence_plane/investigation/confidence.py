"""Confidence cap: one pure function of the evidence, never of model self-report alone.

Confidence is a heuristic label (low|medium|high), not a probability. The code cap always wins
over the model's level; it can only lower it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_ORDER = ("low", "medium", "high")


@dataclass(frozen=True)
class CapResult:
    level: str
    ceiling: str
    reasons: list[str] = field(default_factory=list)


def evidence_richness(blocks: list[dict[str, Any]]) -> str:
    """thin: <=1 structured observed block; moderate: 2; rich: >=3 (notes/incident ignored)."""
    n = sum(
        1
        for b in blocks
        if b.get("type") not in ("incident", "note") and b.get("richness") == "structured"
    )
    return "thin" if n <= 1 else "moderate" if n == 2 else "rich"


_POLL_FAILS = re.compile(r"consecutive_poll_failures=(\d+)")


def observation_impaired(blocks: list[dict[str, Any]]) -> bool:
    """True when the sync-state block shows the pipeline could not be observed recently
    (consecutive poll failures). Evidence about that pipeline may be stale, so confidence is
    capped regardless of what the model says. Not applied to ``connector_unavailable`` incidents
    themselves (observability scope), where it is the subject, not a caveat."""
    for b in blocks:
        if b.get("type") == "sync_state":
            m = _POLL_FAILS.search(str(b.get("text", "")))
            if m and int(m.group(1)) >= 1:
                return True
    return False


def _min(a: str, b: str) -> str:
    return _ORDER[min(_ORDER.index(a), _ORDER.index(b))]


def confidence_cap(
    model_level: str,
    *,
    richness: str,
    contradictions: int,
    missing_info: int,
    citations_validated: bool,
    observation_impaired: bool = False,
) -> CapResult:
    reasons: list[str] = []
    ceiling = {"thin": "low", "moderate": "medium", "rich": "high"}[richness]
    if richness != "rich":
        reasons.append(f"evidence richness is {richness}")
    if not citations_validated:
        ceiling = "low"
        reasons.append("citations were not fully validated")
    if observation_impaired:
        ceiling = "low"
        reasons.append("recent observation of the pipeline was impaired (poll failures)")
    if contradictions >= 1:
        ceiling = "low"
        reasons.append("contradicting evidence present (disqualifies a higher label)")
    if missing_info >= 3:
        ceiling = "low"
        reasons.append("three or more missing-information items")
    elif missing_info >= 1:
        ceiling = _min(ceiling, "medium")
        reasons.append("missing information listed")
    level = _min(model_level if model_level in _ORDER else "low", ceiling)
    return CapResult(level, ceiling, reasons)
