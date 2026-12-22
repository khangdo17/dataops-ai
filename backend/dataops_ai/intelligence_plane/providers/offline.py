"""Offline providers: deterministic, zero cost, no network, never presented as AI.

``OfflineEmbedder`` hashes unigrams+bigrams into 1536 dimensions (signed feature hashing) and
L2-normalizes: a lexical proxy, not a semantic model. ``OfflineLLMClient`` builds a schema-valid
result by rules over the supplied evidence blocks only (``request.context['blocks']``).
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from dataops_ai.intelligence_plane.providers.protocols import (
    EmbedResult,
    LLMRequest,
    LLMResult,
    ProviderUsage,
)

OFFLINE_PROVIDER = "offline"
OFFLINE_MODEL = "offline-rules-v1"
OFFLINE_EMBED_MODEL = "offline-hash-v1"
DIMENSIONS = 1536

_WORD = re.compile(r"[a-z0-9_]+")
_STOP = frozenset(
    "a an and are as at be by for from has have in is it of on or that the this to was were "
    "with".split()
)


def _tokens(text: str) -> list[str]:
    return [t for t in _WORD.findall(text.lower()) if t not in _STOP and len(t) > 1]


class OfflineEmbedder:
    provider = OFFLINE_PROVIDER
    model = OFFLINE_EMBED_MODEL
    dimensions = DIMENSIONS

    def embed(self, texts: list[str]) -> EmbedResult:
        return EmbedResult([self._one(t) for t in texts], ProviderUsage())

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * DIMENSIONS
        toks = _tokens(text)
        feats = toks + [f"{a} {b}" for a, b in zip(toks, toks[1:], strict=False)]
        for f in feats:
            h = hashlib.blake2b(f.encode(), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "big") % DIMENSIONS
            sign = 1.0 if h[4] & 1 else -1.0
            vec[idx] += sign * (1.0 if " " not in f else 0.5)
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0:
            return vec
        return [v / norm for v in vec]


# ----------------------------------------------------------------------------- offline "LLM"
_TIMEOUT = re.compile(r"timeout|timed out|connecttimeout", re.I)
_CONN = re.compile(r"connection refused|connection reset|unreachable|dns", re.I)

# incident type -> (statement template, preferred block types for citation)
_RULES: dict[str, tuple[str, tuple[str, ...]]] = {
    "run_failed": (
        "The run failed; the recorded error text points to: {hint}.",
        ("triggering_run", "source_results", "run_history"),
    ),
    "run_stuck": (
        "The run never reported a final status within the job timeout, consistent with a run "
        "that stopped updating (process ended without a final update).",
        ("triggering_run", "run_history", "source_results"),
    ),
    "run_partial_streak": (
        "Repeated partial runs share the same failing source, consistent with a persistent "
        "problem on that source rather than the whole pipeline.",
        ("run_history", "source_results", "triggering_run"),
    ),
    "freshness_sla_breach": (
        "No successful run has completed within the freshness threshold; the evidence does not "
        "show whether runs stopped being scheduled or are failing.",
        ("freshness", "run_history", "triggering_run"),
    ),
    "schema_drift": (
        "A run reported a status value the normalizer does not recognize, consistent with an "
        "upstream status vocabulary change.",
        ("triggering_run", "run_history"),
    ),
    "connector_unavailable": (
        "DataOps AI cannot currently observe this pipeline: repeated metadata polls failed. This "
        "is an observability problem, not evidence that the pipeline itself is broken.",
        ("sync_state", "connector", "run_history"),
    ),
}
_ACTIONS: dict[str, tuple[str, str]] = {
    "run_failed": ("inspect_run_history", "Compare this run with previous runs of the pipeline."),
    "run_stuck": ("inspect_run_history", "Check whether a later run started normally."),
    "run_partial_streak": (
        "compare_source_results",
        "Compare per-source results across the streak.",
    ),
    "freshness_sla_breach": (
        "check_collection_schedule",
        "Confirm the declared schedule still fires.",
    ),
    "schema_drift": (
        "review_runbook",
        "Review the schema-drift runbook for the unrecognized status.",
    ),
    "connector_unavailable": (
        "verify_connector_credentials_reference",
        "Verify the credential reference resolves; DataOps AI cannot see the value.",
    ),
}
_ORDER = {"low": 0, "medium": 1, "high": 2}


def _hint(blocks: list[dict[str, Any]]) -> str:
    text = " ".join(str(b.get("text", "")) for b in blocks)
    if _TIMEOUT.search(text):
        return "network/connectivity timeouts reaching the upstream sources"
    if _CONN.search(text):
        return "connectivity failures reaching the upstream sources"
    return "an error that the evidence does not further identify"


class OfflineLLMClient:
    """Deterministic rules over the supplied evidence blocks. Not an AI model."""

    provider = OFFLINE_PROVIDER

    def generate(self, request: LLMRequest) -> LLMResult:
        ctx = request.context
        blocks: list[dict[str, Any]] = list(ctx.get("blocks", []))
        itype = str(ctx.get("incident_type", ""))
        ids = {str(b["id"]) for b in blocks}
        observed = [b for b in blocks if b.get("type") != "incident"]
        if itype not in _RULES or len(observed) < 2:
            return LLMResult(self._abstain(itype, blocks), ProviderUsage())
        template, prefer = _RULES[itype]
        cited = [b for t in prefer for b in observed if b.get("type") == t][:3] or observed[:2]
        cited_ids = [str(b["id"]) for b in cited if str(b["id"]) in ids]
        if not cited_ids:
            return LLMResult(self._abstain(itype, blocks), ProviderUsage())
        notes = [
            b
            for b in observed
            if b.get("type") == "note" or "contradict" in str(b.get("text", "")).lower()
        ]
        structured = sum(1 for b in observed if b.get("richness") == "structured")
        level = "medium" if structured >= 2 else "low"
        statement = template.format(hint=_hint(observed))
        action_type, rationale = _ACTIONS[itype]
        out = {
            "incident_summary": f"Offline rule-based summary for a {itype} incident "
            f"({len(observed)} evidence blocks).",
            "scope": "observability" if itype == "connector_unavailable" else "pipeline",
            "root_cause_hypotheses": [
                {
                    "statement": statement,
                    "confidence_level": level,
                    "confidence_basis": "rule-based; derived only from the cited evidence blocks",
                    "supporting_evidence_ids": cited_ids,
                }
            ],
            "supporting_evidence": [
                {
                    "claim": f"Block {b['id']} ({b.get('type')}) fits the hypothesis.",
                    "evidence_ids": [str(b["id"])],
                }
                for b in cited
            ],
            "contradicting_evidence": [
                {
                    "claim": f"Block {b['id']} notes ambiguity or contrary signals.",
                    "evidence_ids": [str(b["id"])],
                }
                for b in notes
            ],
            "missing_information": [
                "Offline rules cannot establish the upstream cause; confirm it outside DataOps AI."
            ],
            "recommended_diagnostic_actions": [
                {
                    "action_type": action_type,
                    "description": rationale,
                    "rationale": "Runbook-style diagnostic step; advisory only.",
                    "evidence_ids": cited_ids[:1],
                }
            ],
            "outcome": "hypotheses",
        }
        return LLMResult(out, ProviderUsage())

    @staticmethod
    def _abstain(itype: str, blocks: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "incident_summary": "Insufficient evidence for the offline rules to propose a cause.",
            "scope": "observability" if itype == "connector_unavailable" else "pipeline",
            "root_cause_hypotheses": [],
            "supporting_evidence": [],
            "contradicting_evidence": [],
            "missing_information": [
                "More evidence blocks are needed before a cause can be proposed."
            ],
            "recommended_diagnostic_actions": [],
            "outcome": "insufficient_evidence",
        }
