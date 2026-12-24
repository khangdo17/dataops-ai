"""Citation / content validator for model output (the model is untrusted)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from dataops_ai.intelligence_plane.evidence.sanitizer import looks_secret_shaped
from dataops_ai.intelligence_plane.investigation.schema import (
    MAX_HYPOTHESES,
    MAX_TEXT,
    InvestigationOutput,
)

MAX_LIST = 20


@dataclass
class ValidationReport:
    ok: bool
    output: InvestigationOutput | None = None
    unsupported_claims: int = 0
    removed: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "unsupported_claims": self.unsupported_claims,
            "removed": self.removed,
            "violations": self.violations,
        }


def _strings(node: Any):
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for n in node:
            yield from _strings(n)
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)


def validate_output(raw: Any, evidence_ids: set[str], incident_type: str) -> ValidationReport:
    """Parse, then check: schema/enums, unknown evidence ids, secret-shaped or over-long strings,
    the connector_unavailable scope rule. Claims with no citation are removed and counted
    (``unsupported_claims``); everything else wrong rejects the output (caller retries once, then
    degrades)."""
    if not isinstance(raw, dict):
        return ValidationReport(False, violations=["schema_invalid: output is not an object"])
    try:
        out = InvestigationOutput.model_validate(raw)
    except ValidationError as exc:
        locs = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})[:6]
        return ValidationReport(False, violations=[f"schema_invalid: {', '.join(locs)}"])
    rep = ValidationReport(True, out)

    def reject(msg: str) -> None:
        rep.ok = False
        if msg not in rep.violations:
            rep.violations.append(msg)

    for s in _strings(out.model_dump()):
        if len(s) > MAX_TEXT:
            reject("over_length_string")
        if looks_secret_shaped(s):
            reject("secret_shaped_string")
    if len(out.root_cause_hypotheses) > MAX_HYPOTHESES:
        reject("too_many_hypotheses")
    for lst in (
        out.supporting_evidence,
        out.contradicting_evidence,
        out.missing_information,
        out.recommended_diagnostic_actions,
    ):
        if len(lst) > MAX_LIST:
            reject("over_length_list")

    def check_ids(ids: list[str], where: str) -> None:
        for i in ids:
            if i not in evidence_ids:
                reject(f"unknown_evidence_id:{where}")

    kept_h = []
    for n, h in enumerate(out.root_cause_hypotheses):
        if not h.supporting_evidence_ids:
            rep.unsupported_claims += 1
            rep.removed.append(f"hypothesis[{n}]")
            continue
        check_ids(h.supporting_evidence_ids, f"hypothesis[{n}]")
        kept_h.append(h)
    out.root_cause_hypotheses = kept_h
    for name in ("supporting_evidence", "contradicting_evidence"):
        kept = []
        for n, c in enumerate(getattr(out, name)):
            if not c.evidence_ids:
                rep.unsupported_claims += 1
                rep.removed.append(f"{name}[{n}]")
                continue
            check_ids(c.evidence_ids, f"{name}[{n}]")
            kept.append(c)
        setattr(out, name, kept)
    for n, a in enumerate(out.recommended_diagnostic_actions):
        check_ids(a.evidence_ids, f"action[{n}]")

    if incident_type == "connector_unavailable" and out.scope != "observability":
        reject("connector_unavailable_scope_must_be_observability")
    if out.outcome == "hypotheses" and not out.root_cause_hypotheses:
        reject("no_supported_hypothesis")
    if out.outcome == "insufficient_evidence" and out.root_cause_hypotheses:
        reject("insufficient_evidence_with_hypotheses")
    return rep
