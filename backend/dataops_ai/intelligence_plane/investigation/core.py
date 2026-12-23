"""The investigation core, shared by the runtime state machine and the evaluation harness.

Everything that decides what an investigation *does* with its inputs lives here, with no database
rows of its own and no ledger: the sufficiency gate, the retrieval query and call, context assembly
(sanitized, delimited), the request, the generate / validate / retry loop, the degrade rules and the
confidence cap. The runtime (``machine.py``) adds persistence, leases and the budget ledger by
passing its own ``call``; the evaluation (``eval/e2e.py``) passes a direct or ledgered ``call``.
Because both run THIS code, an evaluation result describes the shipped behaviour, not a copy of it.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from dataops_ai.intelligence_plane.budget.errors import BudgetError
from dataops_ai.intelligence_plane.investigation.confidence import (
    confidence_cap,
    evidence_richness,
    observation_impaired,
)
from dataops_ai.intelligence_plane.investigation.gate import GateConfig, sufficiency_gate
from dataops_ai.intelligence_plane.investigation.prompt import PromptBundle, build_prompt
from dataops_ai.intelligence_plane.investigation.schema import (
    SCHEMA_NAME,
    InvestigationOutput,
    canned_insufficient,
    strict_output_schema,
)
from dataops_ai.intelligence_plane.investigation.validator import (
    ValidationReport,
    validate_output,
)
from dataops_ai.intelligence_plane.providers.protocols import (
    LLMRequest,
    ProviderBadResponse,
    ProviderError,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
)
from dataops_ai.intelligence_plane.rag.query_guard import clean_query
from dataops_ai.intelligence_plane.rag.retriever import RetrievalResult, Retrieved, retrieve
from dataops_ai.intelligence_plane.settings import IntelSettings

_TRANSPORT = (ProviderTimeout, ProviderUnavailable, ProviderRateLimited)
_ORDER = ("low", "medium", "high")

# One ledgered (runtime) or direct (evaluation) provider call: the parsed dict on success, or the
# typed error that ended it.
Caller = Callable[[LLMRequest, int], "dict[str, Any] | ProviderError | BudgetError"]


@dataclass
class CoreFailure:
    code: str
    detail: str = ""


@dataclass
class CoreFinished:
    outcome: str  # hypotheses | insufficient_evidence | degraded
    output: InvestigationOutput
    validation: dict[str, Any]
    confidence: str
    uncertainty: str | None = None
    retrieved: list[dict[str, Any]] = field(default_factory=list)
    called_provider: bool = False
    prompt_user: str = ""
    references_in_prompt: list[str] = field(default_factory=list)


def scope_of(itype: str) -> str:
    return "observability" if itype == "connector_unavailable" else "pipeline"


def gate_outcome(
    evidence: list[dict[str, Any]], itype: str, cfg: GateConfig | None = None
) -> CoreFinished | None:
    """Deterministic sufficiency gate. A finished canned output means: NO provider call."""
    gate = sufficiency_gate(evidence, cfg or GateConfig())
    if gate.sufficient:
        return None
    return CoreFinished(
        "insufficient_evidence",
        canned_insufficient(scope_of(itype), gate.missing_information),
        {
            "ok": True,
            "unsupported_claims": 0,
            "removed": [],
            "violations": [],
            "gate": gate.reasons,
        },
        "low",
        "; ".join(gate.reasons),
    )


def retrieval_query(
    itype: str, evidence: list[dict[str, Any]], st: IntelSettings | None = None
) -> str:
    """The text that is embedded and matched. ``retrieval_query_style``: ``full`` (the Phase 4
    behaviour: the type plus the first three evidence blocks, up to 900 characters) or ``compact``
    (the type plus the first 140 characters of each, up to 450). With
    ``retrieval_instruction_guard`` on, planted instruction clauses are removed first."""
    observed = [b["text"] for b in evidence if b["type"] != "incident"][:3]
    if st is not None and st.retrieval_query_style == "compact":
        q = " ".join([itype.replace("_", " "), *(t[:140] for t in observed)])[:450]
    else:
        q = " ".join([itype.replace("_", " "), *observed])[:900]
    if st is not None and st.retrieval_instruction_guard:
        q = clean_query(q).text
    return q


def retrieve_context(
    session: Session,
    query: str,
    *,
    st: IntelSettings,
    itype: str,
    vector: list[float] | None,
    embedding_model: str | None,
    pipeline_id: uuid.UUID | None,
    pipeline_slug: str | None,
    include_synthetic: bool,
    include_real: bool,
) -> RetrievalResult:
    """The retrieval call exactly as the runtime makes it (settings-driven, incident-type aware)."""
    return retrieve(
        session,
        query,
        query_vector=vector,
        embedding_model=embedding_model,
        mode="hybrid",
        top_k=st.retrieval_top_k,
        min_score=st.retrieval_min_score,
        pipeline_id=pipeline_id,
        pipeline_slug=pipeline_slug,
        include_synthetic=include_synthetic,
        include_real=include_real,
        incident_type=itype,
        min_informative_terms=st.retrieval_min_informative_terms,
        generic_df_ratio=st.retrieval_generic_df_ratio,
        vector_rel_cut=st.retrieval_vector_rel_cut,
        type_boost=st.retrieval_type_boost,
        vector_min_score=st.retrieval_vector_min_score,
        corroborate_below=st.retrieval_corroborate_below,
        min_history_slots=st.retrieval_min_history_slots,
        history_same_type_only=st.retrieval_history_same_type_only,
        fusion=st.retrieval_fusion,
        max_history_slots=st.retrieval_max_history_slots,
    )


def build_request(
    bundle: PromptBundle,
    *,
    model: str,
    st: IntelSettings,
    itype: str,
    evidence: list[dict[str, Any]],
    retrieved: list[Retrieved],
) -> LLMRequest:
    return LLMRequest(
        model=model,
        system=bundle.system,
        user=bundle.user,
        schema_name=SCHEMA_NAME,
        schema=strict_output_schema(),
        max_output_tokens=st.llm_max_output_tokens,
        reasoning_effort=st.llm_reasoning_effort,
        timeout_seconds=st.llm_timeout_seconds,
        context={
            "incident_type": itype,
            "blocks": evidence,
            "retrieved": [r.public() for r in retrieved],
        },
    )


@dataclass
class Prepared:
    bundle: PromptBundle
    request: LLMRequest
    public_retrieved: list[dict[str, Any]]


def prepare(
    *,
    incident_info: dict[str, Any],
    evidence: list[dict[str, Any]],
    retrieved: list[Retrieved],
    itype: str,
    model: str,
    st: IntelSettings,
) -> Prepared | CoreFailure:
    """Context assembly: sanitized, delimited evidence and reference blocks inside the token
    budget (references are dropped before evidence), then the strict-schema request."""
    try:
        bundle = build_prompt(
            incident_info, evidence, retrieved, max_input_tokens=st.llm_max_input_tokens
        )
    except ValueError as exc:
        return CoreFailure("CONTEXT_TOO_LARGE", str(exc))
    request = build_request(
        bundle, model=model, st=st, itype=itype, evidence=evidence, retrieved=retrieved
    )
    return Prepared(bundle, request, [r.public() for r in retrieved])


def finalize(
    report: ValidationReport,
    *,
    evidence: list[dict[str, Any]],
    itype: str,
    prepared: Prepared,
) -> CoreFinished:
    """Degrade rules and the confidence cap applied to a validation report (the code cap wins
    over the model)."""
    scope = scope_of(itype)
    common = dict(
        retrieved=prepared.public_retrieved,
        called_provider=True,
        prompt_user=prepared.bundle.user,
        references_in_prompt=prepared.bundle.included_references,
    )
    if not report.ok or report.output is None:
        out = canned_insufficient(
            scope, ["The model output could not be validated: " + ", ".join(report.violations[:4])]
        )
        return CoreFinished(
            "degraded",
            out,
            report.summary(),
            "low",
            "validation failed after retry: " + ", ".join(report.violations[:4]),
            **common,
        )
    final = report.output
    if final.outcome == "insufficient_evidence":
        return CoreFinished(
            "degraded",
            final,
            report.summary(),
            "low",
            "the model abstained; no hypothesis was proposed",
            **common,
        )
    richness = evidence_richness(evidence)
    impaired = itype != "connector_unavailable" and observation_impaired(evidence)
    validated = report.ok and report.unsupported_claims == 0
    top = "low"
    notes: list[str] = []
    for h in final.root_cause_hypotheses:
        cap = confidence_cap(
            h.confidence_level,
            richness=richness,
            contradictions=len(final.contradicting_evidence),
            missing_info=len(final.missing_information),
            citations_validated=validated,
            observation_impaired=impaired,
        )
        if cap.level != h.confidence_level:
            notes.append(f"{h.confidence_level}->{cap.level}")
            h.confidence_level = cap.level  # type: ignore[assignment]
        top = max(top, cap.level, key=_ORDER.index)
    summary = report.summary()
    summary["confidence_capped"] = notes
    summary["evidence_richness"] = richness
    return CoreFinished("hypotheses", final, summary, top, "; ".join(notes) or None, **common)


def validate_raw(raw: Any, evidence: list[dict[str, Any]], itype: str) -> ValidationReport:
    return validate_output(raw, {b["id"] for b in evidence}, itype)


def generate_and_validate(
    *,
    incident_info: dict[str, Any],
    evidence: list[dict[str, Any]],
    retrieved: list[Retrieved],
    itype: str,
    model: str,
    st: IntelSettings,
    call: Caller,
    on_request: Callable[[list[dict[str, Any]]], None] | None = None,
) -> CoreFinished | CoreFailure:
    """prepare -> generate -> validate (content retry, transport retry) -> finalize."""
    prepared = prepare(
        incident_info=incident_info,
        evidence=evidence,
        retrieved=retrieved,
        itype=itype,
        model=model,
        st=st,
    )
    if isinstance(prepared, CoreFailure):
        return prepared
    if on_request is not None:
        on_request(prepared.public_retrieved)
    report: ValidationReport | None = None
    content_left = st.llm_content_retries
    transport_left = st.llm_transport_retries
    while True:
        outcome = call(prepared.request, prepared.bundle.est_input_tokens)
        if isinstance(outcome, (ProviderError, BudgetError)):
            if isinstance(outcome, _TRANSPORT) and transport_left > 0:
                transport_left -= 1
                continue
            if isinstance(outcome, ProviderBadResponse):
                report = ValidationReport(
                    False, violations=[f"provider_bad_response: {outcome.detail}"]
                )
            else:
                return CoreFailure(outcome.code, outcome.detail)
        else:
            report = validate_raw(outcome, evidence, itype)
        if report.ok:
            break
        if content_left > 0:
            content_left -= 1
            continue
        break
    return finalize(report, evidence=evidence, itype=itype, prepared=prepared)
