"""The investigation state machine: plain code, no framework.

AdmissionControl -> EvidenceGathering (snapshot taken at request time) -> SufficiencyGate ->
[InsufficientEvidence: canned output, NO provider call] | ContextConstruction (retrieval) ->
budget reserve -> HypothesisGeneration (timeout, transport retry) -> CitationValidation (content
retry) -> [DegradedOutput] -> ConfidenceCap -> persist -> incident_event (investigation_started /
hypothesis, actor ai_agent). It never changes incident state; every failure ends as ``failed`` with
a stable ``error_code``. The LLM is called at-least-once-safe, not exactly-once: each call has its
own ledger reservation, and a crash after send leaves an ``uncertain`` charge.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.data_plane.models import Investigation
from dataops_ai.data_plane.repository import incidents as inc_repo
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.data_plane.repository import registry as registry_repo
from dataops_ai.intelligence_plane.budget import ledger
from dataops_ai.intelligence_plane.budget.admission import check_live_gates
from dataops_ai.intelligence_plane.budget.errors import BudgetError
from dataops_ai.intelligence_plane.evidence.sanitizer import sanitize
from dataops_ai.intelligence_plane.investigation.confidence import (
    confidence_cap,
    evidence_richness,
    observation_impaired,
)
from dataops_ai.intelligence_plane.investigation.gate import GateConfig, sufficiency_gate
from dataops_ai.intelligence_plane.investigation.prompt import build_prompt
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
from dataops_ai.intelligence_plane.providers.openai_client import api_key_present
from dataops_ai.intelligence_plane.providers.protocols import (
    Embedder,
    LLMClient,
    LLMRequest,
    ProviderBadResponse,
    ProviderError,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
)
from dataops_ai.intelligence_plane.rag.embedding import embed_texts
from dataops_ai.intelligence_plane.rag.retriever import Retrieved, retrieve
from dataops_ai.intelligence_plane.settings import IntelSettings

ACTOR = "ai_agent"
_TRANSPORT = (ProviderTimeout, ProviderUnavailable, ProviderRateLimited)


class Abandoned(Exception):
    """The row is no longer ours (lease expired and was reconciled): stop without writing."""


@dataclass
class Deps:
    session_factory: sessionmaker[Session]
    settings: IntelSettings
    llm: LLMClient
    embedder: Embedder | None
    clock: Callable[[], datetime]
    include_synthetic: bool = False  # only evaluations may ask for synthetic history


def _live(llm: LLMClient) -> bool:
    return llm.provider != "offline"


def _own(session: Session, inv_id: uuid.UUID) -> Investigation:
    row = repo.get_investigation(session, inv_id, for_update=True)
    if row is None or row.status != "running":
        raise Abandoned()
    return row


def _touch(deps: Deps, inv_id: uuid.UUID) -> None:
    with deps.session_factory() as s:
        if not repo.heartbeat(
            s, inv_id, now=deps.clock(), lease_seconds=deps.settings.intel_lease_seconds
        ):
            raise Abandoned()
        s.commit()


def _event(
    session: Session, inv: Investigation, event_type: str, now: datetime, detail: dict
) -> None:
    incident = repo.get_incident_row(session, inv.incident_id)
    if incident is not None:
        inc_repo.add_event(
            session,
            incident,
            actor=ACTOR,
            event_type=event_type,
            now=now,
            detail={"investigation_id": str(inv.id), **detail},
        )


def fail(deps: Deps, inv_id: uuid.UUID, code: str, detail: str = "") -> None:
    with deps.session_factory() as s:
        try:
            row = _own(s, inv_id)
        except Abandoned:
            return
        now = deps.clock()
        row.status, row.error_code = "failed", code
        row.error_detail = sanitize(detail, 300) or None
        row.completed_at, row.lease_expires_at = now, None
        row.latency_ms = _latency(row, now)
        s.commit()


def _latency(row: Investigation, now: datetime) -> int | None:
    return None if row.started_at is None else int((now - row.started_at).total_seconds() * 1000)


def _finish(
    deps: Deps,
    inv_id: uuid.UUID,
    *,
    outcome: str,
    output: InvestigationOutput,
    validation: dict[str, Any],
    confidence: str | None,
    uncertainty: str | None = None,
    retrieved: list[dict] | None = None,
) -> None:
    with deps.session_factory() as s:
        row = _own(s, inv_id)
        now = deps.clock()
        row.status, row.outcome = "completed", outcome
        row.result = output.model_dump()
        row.citation_validation = validation
        row.confidence_level, row.uncertainty_reason = confidence, uncertainty
        if retrieved is not None:
            row.retrieved = retrieved
        row.completed_at, row.lease_expires_at = now, None
        row.latency_ms = _latency(row, now)
        if outcome == "hypotheses":
            _event(
                s,
                row,
                "hypothesis",
                now,
                {
                    "outcome": outcome,
                    "confidence_level": confidence,
                    "hypotheses": len(output.root_cause_hypotheses),
                },
            )
        s.commit()


def run_investigation(deps: Deps, inv_id: uuid.UUID) -> None:
    """Run one claimed (``running``) investigation to a terminal state. Never raises for expected
    failures; unexpected exceptions mark the row failed ``INTERNAL_ERROR`` (detail sanitized)."""
    try:
        _run(deps, inv_id)
    except Abandoned:
        return
    except Exception as exc:  # last resort: no hung rows, no leaked detail
        fail(deps, inv_id, "INTERNAL_ERROR", type(exc).__name__)


def _run(deps: Deps, inv_id: uuid.UUID) -> None:
    st = deps.settings
    with deps.session_factory() as s:
        inv = _own(s, inv_id)
        incident = repo.get_incident_row(s, inv.incident_id)
        if incident is None:
            raise Abandoned()
        itype, evidence = incident.type, list(inv.evidence)
        incident_info = {"type": itype, "severity": incident.severity}
        pipeline = registry_repo.get_pipeline_by_id_or_slug(s, inv.pipeline_id)
        slug = pipeline.slug if pipeline else None
        scope = "observability" if itype == "connector_unavailable" else "pipeline"
        _event(
            s,
            inv,
            "investigation_started",
            deps.clock(),
            {"provider": inv.provider, "model": inv.model, "trigger": inv.trigger},
        )
        s.commit()
    incident_info["pipeline"] = slug

    # --- SufficiencyGate (code only): insufficient evidence makes NO provider call
    gate = sufficiency_gate(evidence, GateConfig())
    if not gate.sufficient:
        out = canned_insufficient(scope, gate.missing_information)
        _finish(
            deps,
            inv_id,
            outcome="insufficient_evidence",
            output=out,
            confidence="low",
            validation={
                "ok": True,
                "unsupported_claims": 0,
                "removed": [],
                "violations": [],
                "gate": gate.reasons,
            },
            uncertainty="; ".join(gate.reasons),
        )
        return

    # --- live gates (a refusal here means nothing else happens)
    if _live(deps.llm):
        try:
            check_live_gates(st, key_present=api_key_present())
        except BudgetError as exc:
            fail(deps, inv_id, exc.code, exc.detail)
            return

    # --- ContextConstruction: retrieval (degrades to full-text only, never fails the run)
    _touch(deps, inv_id)
    retrieved = _retrieve(deps, inv_id, itype, slug, evidence)
    try:
        bundle = build_prompt(
            incident_info, evidence, retrieved, max_input_tokens=st.llm_max_input_tokens
        )
    except ValueError as exc:
        fail(deps, inv_id, "CONTEXT_TOO_LARGE", str(exc))
        return
    model = _model_of(deps, inv_id)
    request = LLMRequest(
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
    public_retrieved = [r.public() for r in retrieved]
    with deps.session_factory() as s:
        _own(s, inv_id).retrieved = public_retrieved
        s.commit()

    # --- HypothesisGeneration + CitationValidation
    ids = {b["id"] for b in evidence}
    report: ValidationReport | None = None
    content_left = st.llm_content_retries
    transport_left = st.llm_transport_retries
    while True:
        outcome = _call(deps, inv_id, request, bundle.est_input_tokens)
        if isinstance(outcome, ProviderError) or isinstance(outcome, BudgetError):
            if isinstance(outcome, _TRANSPORT) and transport_left > 0:
                transport_left -= 1
                continue
            if isinstance(outcome, ProviderBadResponse):
                report = ValidationReport(
                    False, violations=[f"provider_bad_response: {outcome.detail}"]
                )
            else:
                fail(deps, inv_id, outcome.code, outcome.detail)
                return
        else:
            report = validate_output(outcome, ids, itype)
        if report.ok:
            break
        if content_left > 0:
            content_left -= 1
            continue
        break

    # --- DegradedOutput
    if not report.ok or report.output is None:
        out = canned_insufficient(
            scope, ["The model output could not be validated: " + ", ".join(report.violations[:4])]
        )
        _finish(
            deps,
            inv_id,
            outcome="degraded",
            output=out,
            confidence="low",
            validation=report.summary(),
            retrieved=public_retrieved,
            uncertainty="validation failed after retry: " + ", ".join(report.violations[:4]),
        )
        return
    final = report.output
    if final.outcome == "insufficient_evidence":
        _finish(
            deps,
            inv_id,
            outcome="degraded",
            output=final,
            confidence="low",
            validation=report.summary(),
            retrieved=public_retrieved,
            uncertainty="the model abstained; no hypothesis was proposed",
        )
        return

    # --- ConfidenceCap (the code cap wins over the model)
    richness = evidence_richness(evidence)
    impaired = itype != "connector_unavailable" and observation_impaired(evidence)
    validated = report.ok and report.unsupported_claims == 0
    order = ("low", "medium", "high")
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
        top = max(top, cap.level, key=order.index)
    summary = report.summary()
    summary["confidence_capped"] = notes
    summary["evidence_richness"] = richness
    _finish(
        deps,
        inv_id,
        outcome="hypotheses",
        output=final,
        confidence=top,
        validation=summary,
        retrieved=public_retrieved,
        uncertainty="; ".join(notes) or None,
    )


def _model_of(deps: Deps, inv_id: uuid.UUID) -> str:
    with deps.session_factory() as s:
        return _own(s, inv_id).model


def _retrieve(
    deps: Deps, inv_id: uuid.UUID, itype: str, slug: str | None, evidence: list[dict[str, Any]]
) -> list[Retrieved]:
    st = deps.settings
    query = " ".join(
        [itype.replace("_", " ")] + [b["text"] for b in evidence if b["type"] != "incident"][:3]
    )[:900]
    vector: list[float] | None = None
    model = None
    emb = deps.embedder
    with deps.session_factory() as s:
        if emb is not None:
            try:
                vector = embed_texts(
                    s,
                    emb,
                    [query],
                    purpose="embedding_query",
                    now=deps.clock,
                    investigation_id=inv_id,
                ).vectors[0]
                model = emb.model
            except (ProviderError, BudgetError):
                vector = None  # full-text only; the investigation still runs
        row = _own(s, inv_id)
        res = retrieve(
            s,
            query,
            query_vector=vector,
            embedding_model=model,
            mode="hybrid",
            top_k=st.retrieval_top_k,
            min_score=st.retrieval_min_score,
            pipeline_id=row.pipeline_id,
            pipeline_slug=slug,
            include_synthetic=deps.include_synthetic,
            include_real=not row.is_simulated,
            incident_type=itype,
            min_informative_terms=st.retrieval_min_informative_terms,
            generic_df_ratio=st.retrieval_generic_df_ratio,
            vector_rel_cut=st.retrieval_vector_rel_cut,
            type_boost=st.retrieval_type_boost,
        )
        s.commit()
        return res.items


def _call(deps: Deps, inv_id: uuid.UUID, request: LLMRequest, est_in: int):
    """One ledgered provider call. Returns the parsed dict, or the typed error/BudgetError that
    ended it (after the matching ledger transition). Never leaves a ``reserved`` row behind."""
    st = deps.settings
    offline = not _live(deps.llm)
    with deps.session_factory() as s:
        row = _own(s, inv_id)
        try:
            res = ledger.reserve(
                s,
                "investigation",
                request.model,
                "chat",
                est_in,
                st.llm_max_output_tokens,
                inv_id,
                deps.clock(),
                provider="offline" if offline else "openai",
            )
        except BudgetError as exc:
            s.rollback()
            return exc
        row.provider_calls += 1
        s.commit()
    t0 = time.monotonic()
    try:
        result = deps.llm.generate(request)
    except ProviderError as exc:
        _transition(deps, res.usage_id, exc, int((time.monotonic() - t0) * 1000))
        return exc
    except BaseException:
        with deps.session_factory() as s:
            ledger.mark_uncertain(s, res.usage_id, now=deps.clock(), error_code="INTERRUPTED")
            s.commit()
        raise
    with deps.session_factory() as s:
        try:
            ledger.settle(
                s,
                res.usage_id,
                result.usage,
                now=deps.clock(),
                latency_ms=int((time.monotonic() - t0) * 1000),
            )
            s.commit()
        except BudgetError:
            s.rollback()  # row was orphaned meanwhile: the amount stays charged as uncertain
    _touch(deps, inv_id)
    return result.parsed_json


def _transition(deps: Deps, usage_id: uuid.UUID, exc: ProviderError, latency_ms: int) -> None:
    action = ledger.classify_provider_error(exc)
    with deps.session_factory() as s:
        try:
            if action == "settle":
                ledger.settle(
                    s,
                    usage_id,
                    exc.usage,
                    now=deps.clock(),
                    latency_ms=latency_ms,
                    outcome="error",
                    error_code=exc.code,
                )
            elif action == "release":
                ledger.release(s, usage_id, now=deps.clock(), error_code=exc.code)
            else:
                ledger.mark_uncertain(s, usage_id, now=deps.clock(), error_code=exc.code)
            s.commit()
        except BudgetError:
            s.rollback()
