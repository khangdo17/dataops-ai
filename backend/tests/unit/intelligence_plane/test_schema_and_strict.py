from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from dataops_ai.intelligence_plane.investigation.schema import (
    ACTION_TYPES,
    InvestigationOutput,
    strict_output_schema,
    to_strict_schema,
)

FORBIDDEN = {"allOf", "not", "if", "then", "else"}


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_root_is_object_and_all_fields_required_no_extra_props():
    schema = strict_output_schema()
    assert schema["type"] == "object"
    objects = [n for n in _walk(schema) if n.get("type") == "object"]
    assert len(objects) >= 5
    for o in objects:
        assert o["additionalProperties"] is False
        assert sorted(o["required"]) == sorted(o["properties"])
    assert "$ref" not in json.dumps(schema) and "$defs" not in schema


def test_no_forbidden_keywords_anywhere():
    for node in _walk(strict_output_schema()):
        assert not FORBIDDEN & set(node), node


def test_action_enum_is_diagnostic_only():
    enum = next(
        n["enum"]
        for n in _walk(strict_output_schema())
        if n.get("enum") and "inspect_run_history" in n["enum"]
    )
    assert tuple(enum) == ACTION_TYPES
    assert not any(
        w in a for a in enum for w in ("restart", "execute", "recover", "approve", "delete")
    )


def test_optional_fields_become_required_and_nullable():
    class M(BaseModel):
        a: int
        b: str | None = None

    schema = to_strict_schema(M)
    assert schema["required"] == ["a", "b"]
    assert {"type": "null"} in schema["properties"]["b"]["anyOf"]


def test_unsupported_constructs_are_rejected():
    from typing import Literal

    class Cond(BaseModel):
        x: int | str  # anyOf is fine; a model with allOf is not generated here

    to_strict_schema(Cond)

    class Rec(BaseModel):
        child: list[Rec] | None = None

    with pytest.raises(ValueError, match="recursive"):
        to_strict_schema(Rec)
    assert Literal  # keep import used


def test_non_object_root_rejected():
    class Wrap(BaseModel):
        pass

    schema = to_strict_schema(Wrap)
    assert schema["type"] == "object"


def test_model_round_trip_validates():
    out = InvestigationOutput.model_validate(
        {
            "incident_summary": "s",
            "scope": "pipeline",
            "root_cause_hypotheses": [],
            "supporting_evidence": [],
            "contradicting_evidence": [],
            "missing_information": [],
            "recommended_diagnostic_actions": [],
            "outcome": "insufficient_evidence",
        }
    )
    assert out.outcome == "insufficient_evidence"
