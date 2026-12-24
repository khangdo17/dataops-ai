"""End-to-end (RAG) evaluation: modes, deterministic gate, and parity with the runtime core.

Real PostgreSQL (isolated database), offline providers only, no network, no key."""

from __future__ import annotations

import inspect
import json
from pathlib import Path

from dataops_ai.intelligence_plane.eval import e2e, harness
from dataops_ai.intelligence_plane.investigation import core, machine
from dataops_ai.intelligence_plane.investigation.machine import Deps, run_investigation
from dataops_ai.intelligence_plane.providers.offline import OfflineEmbedder, OfflineLLMClient

from .conftest import NOW
from .fakes import FakeLLM, cfg, default_ok
from .test_rag import index_all

REPO = Path(__file__).resolve().parents[4]
CASES = {c["id"]: c for c in harness.load_cases(REPO / "eval" / "cases")}


def prepared(ip):
    index_all(ip, REPO)
    return cfg()


def run_mode(ip, case_id, mode, llm=None, embedder=None):
    llm = llm or FakeLLM(
        provider="offline",
        default=lambda r: default_ok(r, scope=core.scope_of(r.context["incident_type"])),
    )
    with ip.factory() as s:
        return llm, e2e.run_case(
            s, CASES[case_id], mode, llm=llm, st=cfg(), embedder=embedder or OfflineEmbedder()
        )


def test_generation_only_puts_no_reference_in_the_prompt(ip):
    prepared(ip)
    llm, rec = run_mode(ip, "run_stuck.correct_root_cause", "generation_only")
    assert rec.references_in_prompt == 0 and "REFERENCE MATERIAL" not in llm.calls[0].user
    assert rec.gold_retrieved is None


def test_oracle_context_supplies_the_gold_runbook(ip):
    prepared(ip)
    llm, rec = run_mode(ip, "run_stuck.correct_root_cause", "oracle_context")
    assert rec.references_in_prompt >= 1
    assert "knowledge/runbooks/run_stuck.md" in [r["source_path"] for r in rec.retrieved]
    assert "REFERENCE MATERIAL" in llm.calls[0].user
    assert rec.gold_retrieved is True


def test_e2e_rag_uses_the_real_retriever_and_records_what_it_returned(ip):
    prepared(ip)
    llm, rec = run_mode(ip, "run_stuck.correct_root_cause", "e2e_rag")
    assert rec.references_in_prompt >= 1
    assert rec.retrieved and all("scores" in r for r in rec.retrieved)
    assert rec.gold_retrieved is True  # the same-type runbook is boosted and matches lexically
    assert "<<<REFERENCE" in llm.calls[0].user  # delimited DATA blocks, as in the runtime
    # the request is the runtime's: strict schema, same system prompt
    assert llm.calls[0].schema_name == "investigation_output"


def test_deterministic_gate_makes_no_retrieval_and_no_call_and_is_reported_separately(ip):
    prepared(ip)
    gated = next(c for c in CASES.values() if c["scenario"] == "missing_evidence")
    llm = FakeLLM(provider="offline", default=lambda r: default_ok(r))
    with ip.factory() as s:
        rec = e2e.run_case(s, gated, "e2e_rag", llm=llm, st=cfg(), embedder=OfflineEmbedder())
    assert rec.deterministic_gate and llm.calls == [] and rec.retrieved == []
    summ = e2e.summarize_mode([rec], [gated])
    assert summ["reached_provider"] == 0 and summ["deterministic_gate"]["cases"] == 1
    assert summ["appropriate_abstention_llm"] is None  # not an LLM measurement


def test_evidence_id_validity_is_labelled_as_not_proof_of_grounding(ip):
    prepared(ip)
    _, rec = run_mode(ip, "run_stuck.correct_root_cause", "generation_only")
    s = e2e.summarize_mode([rec], [CASES[rec.case_id]])
    assert (
        "says nothing about whether retrieved references were used"
        in s["evidence_id_validity_scope"]
    )


def test_paired_delta_attributes_change_per_case(ip):
    index_all(ip, REPO)
    ids = ["run_stuck.correct_root_cause", "run_failed.correct_root_cause"]
    cases = [CASES[i] for i in ids]
    with ip.factory() as s:
        out = e2e.run_suite(
            s,
            cases,
            e2e.MODES,
            llm=OfflineLLMClient(),
            st=cfg(),
            embedder=OfflineEmbedder(),
        )
    assert set(out["modes"]) == set(e2e.MODES)
    d = out["paired_vs_generation_only"]["e2e_rag"]
    assert d["paired_cases"] == 2 and d["improved"] + d["regressed"] + d["unchanged"] == 2
    assert out["modes"]["e2e_rag"]["mean_references_in_prompt"] > 0
    assert out["modes"]["generation_only"]["mean_references_in_prompt"] == 0
    json.dumps(out)  # serializable for persistence


def test_rubric_v2_accepts_equivalent_formulations_and_ignores_non_hypothesis_text():
    exp = {"root_cause_accept": [["status", "(unknown|unhandled|new)"], ["schema", "drift"]]}
    ok = {
        "root_cause_hypotheses": [
            {"statement": "A new or unhandled status value", "confidence_basis": ""}
        ]
    }
    drift = {
        "root_cause_hypotheses": [
            {"statement": "Schema drift in the source", "confidence_basis": ""}
        ]
    }
    only_elsewhere = {
        "root_cause_hypotheses": [{"statement": "Something unrelated", "confidence_basis": ""}],
        "missing_information": ["a new status value?"],
    }
    assert e2e.root_cause_v2(exp, ok) and e2e.root_cause_v2(exp, drift)
    assert e2e.root_cause_v2(exp, only_elsewhere) is False
    assert e2e.root_cause_v2({}, ok) is None


def test_runtime_and_evaluation_run_the_same_core():
    src = inspect.getsource(machine)
    assert "core.generate_and_validate(" in src and "core.gate_outcome(" in src
    assert "core.retrieve_context(" in src and "core.retrieval_query(" in src
    esrc = inspect.getsource(e2e)
    assert "core.generate_and_validate(" in esrc and "core.gate_outcome(" in esrc
    assert "core.retrieve_context(" in esrc and "core.retrieval_query(" in esrc


def test_same_evidence_same_outcome_through_the_runtime_machine_and_the_evaluation(ip):
    index_all(ip, REPO)
    case = CASES["run_failed.correct_root_cause"]
    blocks = [
        {
            "id": "E0",
            "type": "incident",
            "richness": "structured",
            "origin": "live",
            "text": "run_failed incident",
        },
        *case["evidence_blocks"],
    ]
    inc = ip.incident("market_pulse", "run_failed")
    inv = ip.investigation_raw(inc, status="running", evidence=blocks, slug="market_pulse")
    ip.q(
        "update investigation set started_at=:n, lease_expires_at=:l where id=:i",
        n=NOW,
        l=NOW.replace(year=2030),
        i=inv,
    )
    deps = Deps(
        ip.factory,
        cfg(),
        OfflineLLMClient(),
        OfflineEmbedder(),
        lambda: NOW,
        include_synthetic=True,
    )
    run_investigation(deps, inv)
    row = ip.q(
        "select status, outcome, confidence_level, result from investigation where id=:i", i=inv
    )[0]
    ecase = {**case, "evidence_blocks": blocks, "pipeline": "market_pulse"}
    with ip.factory() as s:
        rec = e2e.run_case(
            s, ecase, "e2e_rag", llm=OfflineLLMClient(), st=cfg(), embedder=OfflineEmbedder()
        )
    assert row[0] == "completed"
    assert (row[1], row[2]) == (rec.core_outcome, rec.confidence)
    cited = sorted(
        {i for h in row[3]["root_cause_hypotheses"] for i in h["supporting_evidence_ids"]}
    )
    assert cited == rec.cited_ids
