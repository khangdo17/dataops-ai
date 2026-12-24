"""Test support: scripted fake LLM (call log + failure injection) and settings/builders."""

from __future__ import annotations

import copy
from typing import Any

from dataops_ai.api.config import IntelligenceFields
from dataops_ai.intelligence_plane.providers.protocols import (
    LLMRequest,
    LLMResult,
    ProviderUsage,
)

USAGE = ProviderUsage(
    input_tokens=1200, cached_input_tokens=200, output_tokens=900, reasoning_tokens=700
)


def cfg(**kw: Any) -> IntelligenceFields:
    base: dict[str, Any] = dict(intelligence_enabled=True, llm_provider="offline")
    base.update(kw)
    return IntelligenceFields(**base)


def live_cfg(**kw: Any) -> IntelligenceFields:
    return cfg(llm_provider="openai", llm_live_enabled=True, **kw)


def observed_ids(req: LLMRequest) -> list[str]:
    return [b["id"] for b in req.context["blocks"] if b["type"] != "incident"]


def good_output(
    ids: list[str], *, scope: str = "pipeline", level: str = "high", **over: Any
) -> dict:
    out = {
        "incident_summary": "Summary grounded in the supplied evidence.",
        "scope": scope,
        "root_cause_hypotheses": [
            {
                "statement": "The run failed because of upstream timeouts.",
                "confidence_level": level,
                "confidence_basis": "Matches the cited error text.",
                "supporting_evidence_ids": ids[:2],
            }
        ],
        "supporting_evidence": [
            {"claim": "Error text mentions a timeout.", "evidence_ids": ids[:1]}
        ],
        "contradicting_evidence": [],
        "missing_information": [],
        "recommended_diagnostic_actions": [
            {
                "action_type": "inspect_run_history",
                "description": "Compare earlier runs.",
                "rationale": "Rule out a pattern.",
                "evidence_ids": ids[:1],
            }
        ],
        "outcome": "hypotheses",
    }
    out.update(over)
    return out


class FakeLLM:
    """Scripted outputs. Each script item is a dict (returned), an Exception (raised), a
    ``ProviderUsage``-carrying tuple ``(dict, usage)``, or a callable ``(request) -> item``."""

    def __init__(
        self, script: list[Any] | None = None, *, provider: str = "openai", default: Any = None
    ):
        self.script = list(script or [])
        self.default = default
        self.provider = provider
        self.calls: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResult:
        self.calls.append(request)
        item = self.script.pop(0) if self.script else self.default
        if callable(item):
            item = item(request)
        if isinstance(item, BaseException):
            raise item
        usage = USAGE if self.provider != "offline" else ProviderUsage()
        if isinstance(item, tuple):
            item, usage = item
        if item is None:
            raise AssertionError("FakeLLM script exhausted")
        return LLMResult(copy.deepcopy(item), usage)


def default_ok(req: LLMRequest, **kw: Any) -> dict:
    return good_output(observed_ids(req), **kw)
