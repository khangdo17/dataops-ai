"""Sufficiency gate (code only): decides whether the evidence can support any hypothesis at all.
No evidence, no LLM call."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class GateConfig:
    min_observed_blocks: int = 2  # evidence blocks besides the incident summary itself
    require_incident_block: bool = True


@dataclass(frozen=True)
class GateResult:
    sufficient: bool
    reasons: list[str] = field(default_factory=list)
    missing_information: list[str] = field(default_factory=list)


def sufficiency_gate(blocks: list[dict[str, Any]], cfg: GateConfig | None = None) -> GateResult:
    cfg = cfg or GateConfig()
    observed = [b for b in blocks if b.get("type") != "incident"]
    reasons: list[str] = []
    missing: list[str] = []
    if cfg.require_incident_block and not any(b.get("type") == "incident" for b in blocks):
        reasons.append("NO_INCIDENT_EVIDENCE")
        missing.append("The incident's own evidence is missing.")
    if len(observed) < cfg.min_observed_blocks:
        reasons.append("TOO_FEW_EVIDENCE_BLOCKS")
        missing.append(
            f"At least {cfg.min_observed_blocks} observed evidence blocks (runs, source results, "
            f"sync state, history) are needed; {len(observed)} available."
        )
    return GateResult(not reasons, reasons, missing)
