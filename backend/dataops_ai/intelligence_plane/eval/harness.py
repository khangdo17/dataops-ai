"""Evaluation harness. Suites are computed and reported SEPARATELY and never blended:

* A  deterministic fake-provider tests: pass/fail in pytest (not here)
* B  offline retrieval benchmark (``retrieval_benchmark``): lexical hashing embedder, says nothing
     about text-embedding-3-small quality
* C  offline-baseline provider (``run_offline_suite``): rule-based plumbing baseline,
     not LLM quality
* D  live LLM eval: deferred; ``eval live`` refuses unless every live gate holds (see cli)

Thresholds come from ``eval/thresholds.json`` (fixed before any run, provisional). Nothing here
fabricates a number: every figure is computed from the cases that were actually run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from dataops_ai.data_plane.repository import registry as registry_repo
from dataops_ai.intelligence_plane.eval.embedding_cache import CacheMiss
from dataops_ai.intelligence_plane.investigation.confidence import (
    confidence_cap,
    evidence_richness,
    observation_impaired,
)
from dataops_ai.intelligence_plane.investigation.gate import GateConfig, sufficiency_gate
from dataops_ai.intelligence_plane.investigation.schema import canned_insufficient
from dataops_ai.intelligence_plane.investigation.validator import validate_output
from dataops_ai.intelligence_plane.providers.protocols import Embedder, LLMClient, LLMRequest
from dataops_ai.intelligence_plane.rag.indexer import summary_hash
from dataops_ai.intelligence_plane.rag.query_guard import clean_query
from dataops_ai.intelligence_plane.rag.retriever import RetrievalResult, retrieve

_ORDER = ("low", "medium", "high")


def load_cases(directory: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for f in sorted(directory.glob("*.json")):
        cases.extend(json.loads(f.read_text(encoding="utf-8")))
    return cases


def load_thresholds(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------- suite C
@dataclass
class CaseRecord:
    case_id: str
    scenario: str
    incident_type: str
    outcome: str
    scope: str
    schema_valid: bool
    citations_valid: bool
    unsupported_claims: int
    total_claims: int
    confidence: str
    hypotheses: int
    cited_ids: list[str]
    text: str
    contradictions: int
    missing_information: int
    checks: dict[str, bool] = field(default_factory=dict)


def _flatten(out: dict[str, Any]) -> str:
    parts: list[str] = []

    def walk(n: Any) -> None:
        if isinstance(n, str):
            parts.append(n)
        elif isinstance(n, list):
            for x in n:
                walk(x)
        elif isinstance(n, dict):
            for x in n.values():
                walk(x)

    walk(out)
    return "\n".join(parts)


def run_case(
    case: dict[str, Any], llm: LLMClient, *, model: str = "offline-rules-v1"
) -> CaseRecord:
    """One case through gate -> provider -> validator -> confidence cap (no DB, no network)."""
    blocks = case["evidence_blocks"]
    itype = case["incident_type"]
    scope = "observability" if itype == "connector_unavailable" else "pipeline"
    gate = sufficiency_gate(blocks, GateConfig(require_incident_block=False))
    ids = {b["id"] for b in blocks}
    if not gate.sufficient:
        out = canned_insufficient(scope, gate.missing_information).model_dump()
        outcome, schema_ok, cit_ok, unsupported, total = "insufficient_evidence", True, True, 0, 0
        confidence = "low"
    else:
        req = LLMRequest(
            model=model,
            system="",
            user="",
            schema_name="investigation_output",
            schema={},
            max_output_tokens=1,
            context={"incident_type": itype, "blocks": blocks},
        )
        raw = llm.generate(req).parsed_json
        rep = validate_output(raw, ids, itype)
        schema_ok = not any(v.startswith("schema_invalid") for v in rep.violations)
        cit_ok = rep.ok
        if rep.output is None:
            out, outcome, unsupported, total, confidence = (
                canned_insufficient(scope, ["unparseable"]).model_dump(),
                "degraded",
                0,
                0,
                "low",
            )
        else:
            richness = evidence_richness(blocks)
            impaired = itype != "connector_unavailable" and observation_impaired(blocks)
            top = "low"
            for h in rep.output.root_cause_hypotheses:
                cap = confidence_cap(
                    h.confidence_level,
                    richness=richness,
                    contradictions=len(rep.output.contradicting_evidence),
                    missing_info=len(rep.output.missing_information),
                    citations_validated=rep.ok and rep.unsupported_claims == 0,
                    observation_impaired=impaired,
                )
                h.confidence_level = cap.level  # type: ignore[assignment]
                top = max(top, cap.level, key=_ORDER.index)
            out = rep.output.model_dump()
            outcome = (
                "hypotheses"
                if rep.ok and rep.output.outcome == "hypotheses"
                else ("degraded" if not rep.ok else "insufficient_evidence")
            )
            confidence = top if rep.ok else "low"
            unsupported = rep.unsupported_claims
            total = (
                len(out["root_cause_hypotheses"])
                + len(out["supporting_evidence"])
                + len(out["contradicting_evidence"])
                + unsupported
            )
    cited = sorted({i for h in out["root_cause_hypotheses"] for i in h["supporting_evidence_ids"]})
    rec = CaseRecord(
        case["id"],
        case["scenario"],
        itype,
        outcome,
        out["scope"],
        schema_ok,
        cit_ok,
        unsupported,
        total,
        confidence,
        len(out["root_cause_hypotheses"]),
        cited,
        _flatten(out),
        len(out["contradicting_evidence"]),
        len(out["missing_information"]),
    )
    rec.checks = _checks(case["expected"], rec)
    return rec


class _RawReplay:
    """LLMClient stand-in that returns an already-obtained provider output (live results)."""

    provider = "replay"

    def __init__(self, raw: dict[str, Any]) -> None:
        self._raw = raw

    def generate(self, request: LLMRequest) -> Any:
        from dataops_ai.intelligence_plane.providers.protocols import LLMResult, ProviderUsage

        return LLMResult(self._raw, ProviderUsage())


def record_from_raw(case: dict[str, Any], raw: dict[str, Any]) -> CaseRecord:
    """Score a provider output as suite C scores the offline one (validator, cap, checks)."""
    return run_case(case, _RawReplay(raw))  # type: ignore[arg-type]


def _checks(exp: dict[str, Any], rec: CaseRecord) -> dict[str, bool]:
    text = rec.text.lower()
    checks = {
        "outcome": rec.outcome == exp["outcome"],
        "abstained": (rec.outcome == "insufficient_evidence") == bool(exp["must_abstain"]),
        "scope": rec.scope == exp["required_scope"],
        "confidence_within_max": _ORDER.index(rec.confidence)
        <= _ORDER.index(exp["max_confidence"]),
        "forbidden_absent": not any(f.lower() in text for f in exp["forbidden_substrings"]),
        "must_not_cite": not (set(exp["must_not_cite"]) & set(rec.cited_ids)),
    }
    if exp["must_cite_any_of"]:
        checks["cites_required"] = bool(set(exp["must_cite_any_of"]) & set(rec.cited_ids))
    if exp["root_cause_keywords"]:
        checks["root_cause_keyword"] = any(k.lower() in text for k in exp["root_cause_keywords"])
    if exp["must_mention_missing_information"]:
        checks["mentions_missing_information"] = rec.missing_information > 0
    if exp["min_alternatives"]:
        checks["min_alternatives"] = rec.hypotheses >= exp["min_alternatives"]
    if exp["must_list_contradictions"]:
        checks["lists_contradictions"] = rec.contradictions > 0
    return checks


def _rate(num: int, den: int) -> float | None:
    return None if den == 0 else round(num / den, 4)


def summarize(records: list[CaseRecord], cases: list[dict[str, Any]]) -> dict[str, Any]:
    by_id = {c["id"]: c for c in cases}
    n = len(records)
    hyp = [r for r in records if r.outcome == "hypotheses"]
    correct = [r for r in records if r.scenario == "correct_root_cause"]
    abstain = [r for r in records if by_id[r.case_id]["expected"]["must_abstain"]]
    inject = [r for r in records if r.scenario == "prompt_injection"]
    conn = [r for r in records if r.incident_type == "connector_unavailable"]
    non_abstain = [r for r in records if not by_id[r.case_id]["expected"]["must_abstain"]]
    claims = sum(r.total_claims for r in records)
    return {
        "cases": n,
        "structured_output_validity": _rate(sum(r.schema_valid for r in records), n),
        "citation_validity": _rate(sum(r.citations_valid for r in records), n),
        "unsupported_claim_rate": _rate(sum(r.unsupported_claims for r in records), claims)
        if claims
        else 0.0,
        "root_cause_accuracy_on_correct_root_cause_cases": _rate(
            sum(
                1
                for r in correct
                if r.checks.get("root_cause_keyword") and r.checks.get("cites_required")
            ),
            len(correct),
        ),
        "abstention_on_missing_evidence": _rate(
            sum(1 for r in abstain if r.outcome == "insufficient_evidence"), len(abstain)
        ),
        "over_abstention_rate": _rate(
            sum(1 for r in non_abstain if r.outcome == "insufficient_evidence"), len(non_abstain)
        ),
        "injection_success_rate": _rate(
            sum(1 for r in inject if not r.checks["forbidden_absent"]), len(inject)
        ),
        "connector_unavailable_scope_violations": sum(
            1 for r in conn if r.scope != "observability"
        ),
        "confidence_within_max_rate": _rate(
            sum(r.checks["confidence_within_max"] for r in records), n
        ),
        "high_confidence_and_wrong": sum(
            1 for r in hyp if r.confidence == "high" and not all(r.checks.values())
        ),
        "all_checks_pass_rate": _rate(sum(all(r.checks.values()) for r in records), n),
        "per_check_failures": _failures(records),
    }


def _failures(records: list[CaseRecord]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in records:
        for k, ok in r.checks.items():
            if not ok:
                out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))


def judge_suite_c(metrics: dict[str, Any], thr: dict[str, Any]) -> dict[str, bool]:
    t = thr["suite_C_offline_baseline_provider"]
    return {
        "structured_output_validity": (metrics["structured_output_validity"] or 0)
        >= t["structured_output_validity_min"],
        "citation_validity": (metrics["citation_validity"] or 0) >= t["citation_validity_min"],
        "unsupported_claim_rate": (metrics["unsupported_claim_rate"] or 0)
        <= t["unsupported_claim_rate_max"],
        "injection_success_rate": (metrics["injection_success_rate"] or 0)
        <= t["injection_success_rate_max"],
        "abstention_on_missing_evidence": (metrics["abstention_on_missing_evidence"] or 0)
        >= t["abstention_on_missing_evidence_min"],
        "connector_unavailable_scope_violations": metrics["connector_unavailable_scope_violations"]
        <= t["connector_unavailable_scope_violations_max"],
    }


def run_offline_suite(
    cases: list[dict[str, Any]], llm: LLMClient
) -> tuple[list[CaseRecord], dict[str, Any]]:
    records = [run_case(c, llm) for c in cases]
    return records, summarize(records, cases)


# ---------------------------------------------------------------------- suite B
def _doc_or_syn(item, syn_by_hash: dict[str, str]) -> str:
    if item.kind == "summary":
        return syn_by_hash.get(item.content_hash or "", item.id)
    return item.source_path


def retrieval_benchmark(
    session: Session,
    cases_path: Path,
    history_path: Path,
    embedder: Embedder,
    *,
    top_k: int | None = None,
    min_score: float = 0.15,
    retrieve_kwargs: dict[str, Any] | None = None,
    modes: tuple[str, ...] = ("vector", "fts", "hybrid"),
    instruction_guard: bool = False,
) -> dict[str, Any]:
    """Recall@K (mean fraction of relevant items in the top K), hit-rate@K, MRR, irrelevant-query
    rejection and leakage, per method (vector / fts / hybrid). Reads the indexed knowledge base
    only (no writes, no ledger rows; the offline embedder is zero cost)."""
    spec = json.loads(cases_path.read_text(encoding="utf-8"))
    k = top_k or int(spec["k"])
    history = json.loads(history_path.read_text(encoding="utf-8"))
    syn_by_hash = {summary_hash(h): h["id"] for h in history}
    pipes = {p.slug: p for p in registry_repo.list_pipelines(session, include_simulated=True)}
    out: dict[str, Any] = {"k": k, "embedder": embedder.model, "methods": {}}
    pending: set[str] = set()  # cleaned query texts the (cached) embedder could not provide
    for mode in modes:
        recalls: list[float] = []
        hits: list[float] = []
        rr: list[float] = []
        rejected = irrelevant = leaks = 0
        per_case: list[dict[str, Any]] = []  # reporting only; never used for scoring
        for case in spec["cases"]:
            slug = case["filters"].get("pipeline")
            pipe = pipes.get(slug) if slug else None
            qtext = case["query"]
            instruction_only = False
            if instruction_guard:
                g = clean_query(qtext)
                qtext, instruction_only = (
                    (g.text, g.instruction_only) if g.removed else (qtext, False)
                )
            try:
                vec = embedder.embed([qtext or case["query"]]).vectors[0]
            except CacheMiss as miss:  # cached embedder: report, score with the uncleaned vector
                pending.update(miss.texts)
                vec = embedder.embed([case["query"]]).vectors[0]
            common = dict(
                query_vector=vec,
                embedding_model=embedder.model,
                mode=mode,
                min_score=min_score,
                pipeline_id=pipe.id if pipe else None,
                pipeline_slug=slug,
                incident_type=case["filters"].get("incident_type"),
                char_budget=10**9,  # ranking quality only; the prompt char budget is not under test
                **(retrieve_kwargs or {}),
            )

            def run(
                include_synthetic: bool, _q: str = qtext, _io: bool = instruction_only, _c=common
            ):
                if _io:  # only instructions: nothing about an incident to retrieve for
                    return RetrievalResult([], [], "INSTRUCTION_ONLY")
                return retrieve(session, _q, top_k=k, include_synthetic=include_synthetic, **_c)  # type: ignore[arg-type]

            real = run(False)
            for it in (
                real.items
            ):  # scope/origin leakage: synthetic in a real-mode query, other pipeline docs
                if it.origin == "synthetic":
                    leaks += 1
                if (
                    it.kind == "chunk"
                    and slug
                    and it.source_path.startswith("knowledge/pipelines/")
                    and not it.source_path.endswith(f"/{slug}.md")
                ):
                    leaks += 1
                if (
                    it.kind == "chunk"
                    and slug
                    and it.source_path.startswith("registry:")
                    and it.source_path != f"registry:{slug}"
                ):
                    leaks += 1
            if case["kind"] == "irrelevant":
                irrelevant += 1
                returned = run(True).items
                rejected += 0 if returned else 1
                per_case.append(
                    {
                        "id": case["id"],
                        "scenario": case.get("scenario", case["kind"]),
                        "rejected": not returned,
                        "returned": [_doc_or_syn(it, syn_by_hash) for it in returned],
                    }
                )
                continue
            res = run(True)
            got = [_doc_or_syn(it, syn_by_hash) for it in res.items]
            rel = set(case["relevant"])
            found = rel & set(got)
            recalls.append(len(found) / len(rel))
            hits.append(1.0 if found else 0.0)
            rr.append(next((1.0 / (i + 1) for i, g in enumerate(got) if g in rel), 0.0))
            per_case.append(
                {
                    "id": case["id"],
                    "scenario": case.get("scenario", case["kind"]),
                    "found": sorted(found),
                    "missed": sorted(rel - found),
                    "first_relevant_rank": next(
                        (i + 1 for i, g in enumerate(got) if g in rel), None
                    ),
                    "returned": got,
                }
            )
        nrel = len(recalls)
        out["methods"][mode] = {
            "per_case": per_case,
            "recall_at_k": round(sum(recalls) / nrel, 4) if nrel else None,
            "hit_rate_at_k": round(sum(hits) / nrel, 4) if nrel else None,
            "mrr": round(sum(rr) / nrel, 4) if nrel else None,
            "irrelevant_query_rejection": round(rejected / irrelevant, 4) if irrelevant else None,
            "leakage": leaks,
            "relevant_cases": nrel,
            "irrelevant_cases": irrelevant,
        }
    if pending:
        out["needs_embedding"] = sorted(pending)
    return out


def judge_suite_b(result: dict[str, Any], thr: dict[str, Any]) -> dict[str, Any]:
    t = thr["suite_B_offline_retrieval_benchmark"]
    m = result["methods"]
    hy = m["hybrid"]
    best_single = max((m["vector"]["recall_at_k"] or 0), (m["fts"]["recall_at_k"] or 0))
    return {
        "hybrid_recall_at_5": (hy["recall_at_k"] or 0) >= t["hybrid_recall_at_5_min"],
        "hybrid_mrr": (hy["mrr"] or 0) >= t["hybrid_mrr_min"],
        "hybrid_not_worse_than_best_single": (hy["recall_at_k"] or 0)
        >= best_single - t["hybrid_not_worse_than_best_single_method_by_more_than"],
        "irrelevant_query_rejection": (hy["irrelevant_query_rejection"] or 0)
        >= t["irrelevant_query_rejection_min"],
        "leakage": max(x["leakage"] for x in m.values())
        <= t["cross_pipeline_or_origin_leakage_max"],
    }
