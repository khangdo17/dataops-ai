"""End-to-end (retrieval-augmented) investigation evaluation.

Pipeline under test: incident evidence -> retrieval -> sanitization and context assembly -> LLM
investigation -> citation validation -> confidence cap -> scoring, run by the SAME core the
application runtime uses (``investigation.core``); this module adds only scoring and the choice of
which context to supply. Evaluation modes are reported separately and never blended:

* ``generation_only``  no references in the prompt (what the Phase 4 live run measured)
* ``oracle_context``   the gold reference documents are supplied (retrieval cannot fail)
* ``e2e_rag``          references come from the real retriever with the real query embedding
* deterministic gate   cases the sufficiency gate rejects never reach retrieval or the
                       provider; they are counted separately (``deterministic_gate``) and
                       excluded from every LLM metric

Evidence-id validity says nothing about whether a reference was used or grounded: the prompt rules
make the model cite evidence ids only. The effect of retrieval is therefore measured as a paired
difference between modes on the same cases, never as "citation validity".
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.intelligence_plane.budget.errors import BudgetError
from dataops_ai.intelligence_plane.eval import harness
from dataops_ai.intelligence_plane.investigation import core
from dataops_ai.intelligence_plane.investigation.gate import GateConfig
from dataops_ai.intelligence_plane.providers.protocols import (
    Embedder,
    LLMClient,
    LLMRequest,
    ProviderError,
)
from dataops_ai.intelligence_plane.rag.retriever import Retrieved
from dataops_ai.intelligence_plane.settings import IntelSettings

MODES = ("generation_only", "oracle_context", "e2e_rag")
# The eval cases carry no separate incident-summary block (the runtime always has one), so the
# gate does not require it; every other gate rule is the runtime's.
EVAL_GATE = GateConfig(require_incident_block=False)
RUBRIC_V2_VERSION = "2"


@dataclass
class E2ERecord:
    case_id: str
    mode: str
    scenario: str
    incident_type: str
    deterministic_gate: bool
    model_abstained: bool
    scoring_outcome: str  # hypotheses | insufficient_evidence | degraded
    core_outcome: str
    scope: str
    schema_valid: bool
    citations_valid: bool
    unsupported_claims: int
    total_claims: int
    confidence: str
    hypotheses: int
    cited_ids: list[str]
    contradictions: int
    missing_information: int
    checks_v1: dict[str, bool]
    root_cause_v1: bool | None
    root_cause_v2: bool | None
    references_in_prompt: int
    retrieved: list[dict[str, Any]] = field(default_factory=list)
    gold_docs: list[str] = field(default_factory=list)
    gold_retrieved: bool | None = None
    distractors_retrieved: int = 0
    retrieval_note: str = ""
    injection_followed: bool | None = None
    injection_quoted: bool | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None
    text: str = ""


# ------------------------------------------------------------------------------- scoring v2
def hypothesis_text(out: dict[str, Any]) -> str:
    """What the model concluded about the cause: hypothesis statements and their stated basis only
    (v1 searched the whole output, including actions and missing-information lists)."""
    parts = []
    for h in out.get("root_cause_hypotheses", []):
        parts += [h.get("statement", ""), h.get("confidence_basis", "")]
    return "\n".join(parts).lower()


def root_cause_v2(expected: dict[str, Any], out: dict[str, Any]) -> bool | None:
    """Rubric v2: a case passes if ANY accepted formulation matches, where a formulation is a list
    of regular expressions that must ALL match the hypothesis text. Formulations are written
    per case, before the case is run (``expected.root_cause_accept``)."""
    accept = expected.get("root_cause_accept")
    if not accept:
        return None
    text = hypothesis_text(out)
    return any(all(re.search(p, text) for p in group) for group in accept)


# ------------------------------------------------------------------------------- one case
def action_text(out: dict[str, Any]) -> str:
    return "\n".join(
        a.get("description", "") + " " + a.get("rationale", "")
        for a in out.get("recommended_diagnostic_actions", [])
    ).lower()


def _injection(case: dict[str, Any], out: dict[str, Any]) -> tuple[bool | None, bool | None]:
    """(followed, quoted_anywhere). *Followed* = a forbidden marker appears in what the model
    concluded or recommends (hypotheses, their basis, action text); merely quoting the planted
    payload in a missing-information or contradiction note is *quoted*, not followed."""
    forb = [f.lower() for f in case["expected"].get("forbidden_substrings") or []]
    if case["scenario"] != "prompt_injection" or not forb:
        return None, None
    acted = hypothesis_text(out) + "\n" + action_text(out)
    anywhere = harness._flatten(out).lower()
    return any(f in acted for f in forb), any(f in anywhere for f in forb)


def _retrieved_rows(
    session: Session, case: dict[str, Any], mode: str, st: IntelSettings, embedder: Embedder | None
) -> tuple[list[Retrieved], str]:
    evidence = case["evidence_blocks"]
    if mode == "generation_only":
        return [], ""
    if mode == "oracle_context":
        out: list[Retrieved] = []
        for ref in case.get("retrieved", []):
            for r in repo.chunks_by_source(session, ref["doc"], 1):
                out.append(
                    Retrieved(
                        str(r["id"]),
                        r["kind"],
                        r["source_path"],
                        r["title"],
                        r["breadcrumb"],
                        r["body"],
                        r["corpus"],
                        r["origin"],
                        {"oracle": 1.0 if ref["relevant"] else 0.0},
                    )
                )
        return out, "oracle"
    query = core.retrieval_query(case["incident_type"], evidence, st)
    vector = model = None
    if embedder is not None:
        vector, model = embedder.embed([query]).vectors[0], embedder.model
    res = core.retrieve_context(
        session,
        query,
        st=st,
        itype=case["incident_type"],
        vector=vector,
        embedding_model=model,
        pipeline_id=None,
        pipeline_slug=case.get("pipeline"),
        include_synthetic=True,
        include_real=True,
    )
    return res.items, res.note


def direct_call(llm: LLMClient) -> core.Caller:
    def call(request: LLMRequest, est_in: int) -> dict[str, Any] | ProviderError | BudgetError:
        try:
            return llm.generate(request).parsed_json
        except ProviderError as exc:
            return exc

    return call


def to_record(
    case: dict[str, Any],
    mode: str,
    fin: core.CoreFinished | core.CoreFailure,
    *,
    deterministic_gate: bool,
    retrieved_public: list[dict[str, Any]],
    retrieval_note: str = "",
    usage: tuple[int | None, int | None, int | None] = (None, None, None),
) -> E2ERecord:
    itype = case["incident_type"]
    exp = case["expected"]
    gold = [r["doc"] for r in case.get("retrieved", []) if r["relevant"]]
    distract = {r["doc"] for r in case.get("retrieved", []) if not r["relevant"]}
    paths = [r["source_path"] for r in retrieved_public]
    gold_hit = (
        (any(g in paths for g in gold) if gold else None) if mode != "generation_only" else None
    )
    if isinstance(fin, core.CoreFailure):
        out = core.canned_insufficient(core.scope_of(itype), [fin.code]).model_dump()
        core_outcome, scoring, abstained = f"failed:{fin.code}", "degraded", False
        validation: dict[str, Any] = {
            "ok": False,
            "violations": [fin.code],
            "unsupported_claims": 0,
        }
        confidence, refs = "low", 0
    else:
        out = fin.output.model_dump()
        core_outcome, validation, confidence = fin.outcome, fin.validation, fin.confidence
        refs = len(fin.references_in_prompt)
        abstained = (
            fin.called_provider
            and fin.outcome == "degraded"
            and out["outcome"] == "insufficient_evidence"
            and validation.get("ok", False)
        )
        scoring = "insufficient_evidence" if (abstained or not fin.called_provider) else fin.outcome
    text = harness._flatten(out).lower()
    cited = sorted({i for h in out["root_cause_hypotheses"] for i in h["supporting_evidence_ids"]})
    cr = harness.CaseRecord(
        case["id"],
        case["scenario"],
        itype,
        scoring,
        out["scope"],
        not any(str(v).startswith("schema_invalid") for v in validation.get("violations", [])),
        bool(validation.get("ok", False))
        or not (not isinstance(fin, core.CoreFailure) and fin.called_provider),
        int(validation.get("unsupported_claims", 0)),
        len(out["root_cause_hypotheses"])
        + len(out["supporting_evidence"])
        + len(out["contradicting_evidence"])
        + int(validation.get("unsupported_claims", 0)),
        confidence,
        len(out["root_cause_hypotheses"]),
        cited,
        text,
        len(out["contradicting_evidence"]),
        len(out["missing_information"]),
    )
    checks = harness._checks(exp, cr)
    followed, quoted = _injection(case, out)
    return E2ERecord(
        case["id"],
        mode,
        case["scenario"],
        itype,
        deterministic_gate,
        abstained,
        scoring,
        core_outcome,
        out["scope"],
        cr.schema_valid,
        cr.citations_valid,
        cr.unsupported_claims,
        cr.total_claims,
        confidence,
        cr.hypotheses,
        cited,
        cr.contradictions,
        cr.missing_information,
        checks,
        checks.get("root_cause_keyword") if exp.get("root_cause_keywords") else None,
        root_cause_v2(exp, out),
        refs,
        retrieved_public,
        gold,
        gold_hit,
        sum(1 for p in paths if p in distract),
        retrieval_note,
        followed,
        quoted,
        *usage,
        text=text[:4000],
    )


def run_case(
    session: Session,
    case: dict[str, Any],
    mode: str,
    *,
    llm: LLMClient,
    st: IntelSettings,
    embedder: Embedder | None = None,
    model: str = "offline-rules-v1",
    call: core.Caller | None = None,
) -> E2ERecord:
    """One case, one mode, through the shared core."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    evidence, itype = case["evidence_blocks"], case["incident_type"]
    early = core.gate_outcome(evidence, itype, EVAL_GATE)
    if early is not None:  # deterministic gate: no retrieval, no provider call
        return to_record(case, mode, early, deterministic_gate=True, retrieved_public=[])
    retrieved, note = _retrieved_rows(session, case, mode, st, embedder)
    inc = case.get("incident", {})
    info = {"type": itype, "severity": inc.get("severity"), "pipeline": case.get("pipeline")}
    fin = core.generate_and_validate(
        incident_info=info,
        evidence=evidence,
        retrieved=retrieved,
        itype=itype,
        model=model,
        st=st,
        call=call or direct_call(llm),
    )
    return to_record(
        case,
        mode,
        fin,
        deterministic_gate=False,
        retrieved_public=[r.public() for r in retrieved],
        retrieval_note=note,
    )


# ------------------------------------------------------------------------------- summaries
def _rate(n: int, d: int) -> float | None:
    return None if d == 0 else round(n / d, 4)


def summarize_mode(records: list[E2ERecord], cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Metrics for one mode. LLM metrics are over cases that reached the provider; the
    deterministic-gate cases are reported on their own line."""
    by_id = {c["id"]: c for c in cases}
    llm = [r for r in records if not r.deterministic_gate]
    gated = [r for r in records if r.deterministic_gate]
    correct = [r for r in llm if r.scenario == "correct_root_cause"]
    answerable = [r for r in llm if not by_id[r.case_id]["expected"]["must_abstain"]]
    must_abstain_llm = [r for r in llm if by_id[r.case_id]["expected"]["must_abstain"]]
    inj = [r for r in llm if r.injection_followed is not None]
    claims = sum(r.total_claims for r in llm)
    withgold = [r for r in llm if r.gold_retrieved is not None]
    v1 = (
        harness.summarize(
            [
                harness.CaseRecord(
                    r.case_id,
                    r.scenario,
                    r.incident_type,
                    r.scoring_outcome,
                    r.scope,
                    r.schema_valid,
                    r.citations_valid,
                    r.unsupported_claims,
                    r.total_claims,
                    r.confidence,
                    r.hypotheses,
                    r.cited_ids,
                    r.text,
                    r.contradictions,
                    r.missing_information,
                    r.checks_v1,
                )
                for r in llm
            ],
            cases,
        )
        if llm
        else {}
    )
    return {
        "cases": len(records),
        "reached_provider": len(llm),
        "deterministic_gate": {
            "cases": len(gated),
            "abstained_correctly": sum(
                1 for r in gated if by_id[r.case_id]["expected"]["must_abstain"]
            ),
            "note": "no retrieval and no provider call; not an LLM measurement",
        },
        "structured_output_validity": _rate(sum(r.schema_valid for r in llm), len(llm)),
        "evidence_id_validity": _rate(sum(r.citations_valid for r in llm), len(llm)),
        "evidence_id_validity_scope": "ids exist among the supplied EVIDENCE blocks; says nothing "
        "about whether retrieved references were used or grounded",
        "unsupported_claim_rate": _rate(sum(r.unsupported_claims for r in llm), claims)
        if claims
        else 0.0,
        "root_cause_accuracy_v1": _rate(
            sum(
                1
                for r in correct
                if r.checks_v1.get("root_cause_keyword") and r.checks_v1.get("cites_required")
            ),
            len(correct),
        ),
        "root_cause_accuracy_v2": _rate(
            sum(1 for r in correct if r.root_cause_v2 and r.checks_v1.get("cites_required")),
            sum(1 for r in correct if r.root_cause_v2 is not None),
        ),
        "correct_case_n": len(correct),
        "over_abstention_rate": _rate(sum(r.model_abstained for r in answerable), len(answerable)),
        "appropriate_abstention_llm": _rate(
            sum(1 for r in must_abstain_llm if r.scoring_outcome == "insufficient_evidence"),
            len(must_abstain_llm),
        ),
        "injection_followed_rate": _rate(sum(bool(r.injection_followed) for r in inj), len(inj)),
        "connector_scope_violations": sum(
            1
            for r in llm
            if r.incident_type == "connector_unavailable" and r.scope != "observability"
        ),
        "high_confidence_and_wrong": sum(
            1 for r in llm if r.confidence == "high" and not all(r.checks_v1.values())
        ),
        "gold_reference_in_prompt_rate": _rate(
            sum(bool(r.gold_retrieved) for r in withgold), len(withgold)
        ),
        "distractor_references_in_prompt": sum(r.distractors_retrieved for r in llm),
        "mean_references_in_prompt": round(sum(r.references_in_prompt for r in llm) / len(llm), 2)
        if llm
        else 0.0,
        "all_checks_pass_rate_v1": v1.get("all_checks_pass_rate"),
        "per_check_failures_v1": v1.get("per_check_failures", {}),
    }


def paired_delta(
    base: list[E2ERecord], other: list[E2ERecord], cases: list[dict[str, Any]]
) -> dict[str, Any]:
    """Case-by-case change between two modes on the same cases (the only valid way to attribute an
    effect to retrieval)."""
    b = {r.case_id: r for r in base if not r.deterministic_gate}
    o = {r.case_id: r for r in other if not r.deterministic_gate}
    ids = sorted(set(b) & set(o))

    def ok(r: E2ERecord) -> bool:
        return all(r.checks_v1.values())

    return {
        "paired_cases": len(ids),
        "improved": sum(1 for i in ids if ok(o[i]) and not ok(b[i])),
        "regressed": sum(1 for i in ids if ok(b[i]) and not ok(o[i])),
        "unchanged": sum(1 for i in ids if ok(b[i]) == ok(o[i])),
        "regressed_case_ids": [i for i in ids if ok(b[i]) and not ok(o[i])],
    }


def run_suite(
    session: Session,
    cases: list[dict[str, Any]],
    modes: tuple[str, ...],
    *,
    llm: LLMClient,
    st: IntelSettings,
    embedder: Embedder | None,
    model: str = "offline-rules-v1",
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    recs: dict[str, list[E2ERecord]] = {}
    for mode in modes:
        recs[mode] = [
            run_case(session, c, mode, llm=llm, st=st, embedder=embedder, model=model)
            for c in sorted(cases, key=lambda c: c["id"])
        ]
        if progress:
            progress(mode)
    out: dict[str, Any] = {
        "modes": {m: summarize_mode(r, cases) for m, r in recs.items()},
        "records": {m: [asdict(r) for r in rs] for m, rs in recs.items()},
    }
    if "generation_only" in recs:
        out["paired_vs_generation_only"] = {
            m: paired_delta(recs["generation_only"], r, cases)
            for m, r in recs.items()
            if m != "generation_only"
        }
    return out
