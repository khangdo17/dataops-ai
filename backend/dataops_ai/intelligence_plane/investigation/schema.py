"""Structured investigation output (Pydantic) and the strict-JSON-Schema helper.

The recommended-action enum contains only diagnostic actions: no recovery/executable action
exists, so the model cannot propose one (CLAUDE.md: recovery is advisory/human-gated).
"""

from __future__ import annotations

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1"
SCHEMA_NAME = "investigation_output"

ACTION_TYPES = (
    "inspect_run_history",
    "compare_source_results",
    "check_upstream_status_page",
    "review_runbook",
    "verify_connector_credentials_reference",
    "check_collection_schedule",
    "escalate_to_pipeline_owner",
)
ConfidenceLevel = Literal["low", "medium", "high"]
ActionType = Literal[
    "inspect_run_history",
    "compare_source_results",
    "check_upstream_status_page",
    "review_runbook",
    "verify_connector_credentials_reference",
    "check_collection_schedule",
    "escalate_to_pipeline_owner",
]

MAX_HYPOTHESES = 3
MAX_TEXT = 2000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Hypothesis(_Strict):
    statement: str
    confidence_level: ConfidenceLevel
    confidence_basis: str
    supporting_evidence_ids: list[str]


class Claim(_Strict):
    claim: str
    evidence_ids: list[str]


class DiagnosticAction(_Strict):
    action_type: ActionType
    description: str
    rationale: str
    evidence_ids: list[str]


class InvestigationOutput(_Strict):
    incident_summary: str
    scope: Literal["pipeline", "observability"]
    root_cause_hypotheses: list[Hypothesis]
    supporting_evidence: list[Claim]
    contradicting_evidence: list[Claim]
    missing_information: list[str]
    recommended_diagnostic_actions: list[DiagnosticAction]
    outcome: Literal["hypotheses", "insufficient_evidence"]


_FORBIDDEN = ("allOf", "not", "if", "then", "else")
# Validation keywords OpenAI strict mode does not accept; enforced in code after parsing instead.
_DROPPED = (
    "default",
    "title",
    "minItems",
    "maxItems",
    "minLength",
    "maxLength",
    "pattern",
    "examples",
)


def to_strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic model -> OpenAI strict ``json_schema``: object root, every field required
    (optional ones become nullable), ``additionalProperties: false`` everywhere, ``$ref``
    inlined, and none of ``allOf/not/if/then/else``. Raises ``ValueError`` otherwise."""
    raw = model.model_json_schema(ref_template="#/$defs/{model}")
    defs = raw.pop("$defs", {})

    def walk(node: Any, seen: tuple[str, ...] = ()) -> Any:
        if isinstance(node, list):
            return [walk(n, seen) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            name = node["$ref"].rsplit("/", 1)[-1]
            if name in seen:
                raise ValueError(f"recursive schema {name} is not supported")
            return walk(copy.deepcopy(defs[name]), (*seen, name))
        bad = [k for k in _FORBIDDEN if k in node]
        if bad:
            raise ValueError(f"unsupported schema keyword(s) {bad}")
        out = {k: walk(v, seen) for k, v in node.items() if k not in _DROPPED}
        if out.get("type") == "object" or "properties" in out:
            props = out.get("properties", {})
            required = set(node.get("required", []))
            # optional property -> required + nullable
            for name, sub in list(props.items()):
                if name not in required:
                    props[name] = _nullable(sub)
            out["properties"] = props
            out["required"] = list(props)
            out["additionalProperties"] = False
        return out

    schema = walk(raw)
    if schema.get("type") != "object":
        raise ValueError("root schema must be an object")
    return schema


def _nullable(sub: dict[str, Any]) -> dict[str, Any]:
    if "anyOf" in sub:
        if not any(s.get("type") == "null" for s in sub["anyOf"]):
            sub["anyOf"].append({"type": "null"})
        return sub
    return {"anyOf": [sub, {"type": "null"}]}


def strict_output_schema() -> dict[str, Any]:
    return to_strict_schema(InvestigationOutput)


def canned_insufficient(scope: str, missing: list[str]) -> InvestigationOutput:
    """Schema-valid output used when the sufficiency gate fires (no provider call)."""
    return InvestigationOutput(
        incident_summary="There is not enough evidence to propose a root cause.",
        scope=scope,  # type: ignore[arg-type]
        root_cause_hypotheses=[],
        supporting_evidence=[],
        contradicting_evidence=[],
        missing_information=missing,
        recommended_diagnostic_actions=[],
        outcome="insufficient_evidence",
    )


__all__ = [
    "ACTION_TYPES",
    "SCHEMA_NAME",
    "SCHEMA_VERSION",
    "Field",
    "InvestigationOutput",
    "canned_insufficient",
    "strict_output_schema",
    "to_strict_schema",
]
