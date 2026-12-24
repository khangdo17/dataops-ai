from __future__ import annotations

import copy

import pytest

from dataops_ai.intelligence_plane.investigation.confidence import (
    confidence_cap,
    evidence_richness,
)
from dataops_ai.intelligence_plane.investigation.gate import GateConfig, sufficiency_gate
from dataops_ai.intelligence_plane.investigation.validator import validate_output


def blk(i, typ="triggering_run", richness="structured"):
    return {"id": f"E{i}", "type": typ, "richness": richness, "origin": "live", "text": "t"}


# --------------------------------------------------------------------------------- gate
def test_gate_needs_incident_and_two_observed_blocks():
    assert sufficiency_gate([blk(1, "incident"), blk(2), blk(3, "run_history")]).sufficient
    r = sufficiency_gate([blk(1, "incident"), blk(2)])
    assert not r.sufficient and r.reasons == ["TOO_FEW_EVIDENCE_BLOCKS"] and r.missing_information
    r = sufficiency_gate([blk(1), blk(2)])
    assert r.reasons == ["NO_INCIDENT_EVIDENCE"]
    assert sufficiency_gate([blk(1), blk(2)], GateConfig(require_incident_block=False)).sufficient
    assert not sufficiency_gate([]).sufficient


# --------------------------------------------------------------------------------- cap
def test_market_pulse_thin_shape_cannot_exceed_low():
    thin = [blk(1, "incident"), blk(2, "source_results", "coarse"), blk(3, "triggering_run")]
    assert evidence_richness(thin) == "thin"
    r = confidence_cap(
        "high", richness="thin", contradictions=0, missing_info=0, citations_validated=True
    )
    assert r.level == "low" and "evidence richness is thin" in r.reasons[0]


@pytest.mark.parametrize(
    "kw,expected",
    [
        (dict(richness="rich", contradictions=0, missing_info=0, citations_validated=True), "high"),
        (
            dict(richness="moderate", contradictions=0, missing_info=0, citations_validated=True),
            "medium",
        ),
        (
            dict(richness="rich", contradictions=1, missing_info=0, citations_validated=True),
            "low",
        ),
        (dict(richness="rich", contradictions=2, missing_info=0, citations_validated=True), "low"),
        (
            dict(richness="rich", contradictions=0, missing_info=1, citations_validated=True),
            "medium",
        ),
        (dict(richness="rich", contradictions=0, missing_info=3, citations_validated=True), "low"),
        (dict(richness="rich", contradictions=0, missing_info=0, citations_validated=False), "low"),
    ],
)
def test_cap_table_code_wins_over_model(kw, expected):
    assert confidence_cap("high", **kw).level == expected


def test_cap_never_raises_the_model_level():
    r = confidence_cap(
        "low", richness="rich", contradictions=0, missing_info=0, citations_validated=True
    )
    assert r.level == "low"
    assert (
        confidence_cap(
            "bogus", richness="rich", contradictions=0, missing_info=0, citations_validated=True
        ).level
        == "low"
    )


def test_richness_counts_only_structured_observed_blocks():
    assert (
        evidence_richness([blk(1, "incident"), blk(2), blk(3, "run_history"), blk(4, "sync_state")])
        == "rich"
    )
    assert evidence_richness([blk(1, "note", "structured"), blk(2, richness="coarse")]) == "thin"


# --------------------------------------------------------------------------------- validator
GOOD = {
    "incident_summary": "s",
    "scope": "pipeline",
    "root_cause_hypotheses": [
        {
            "statement": "h",
            "confidence_level": "medium",
            "confidence_basis": "b",
            "supporting_evidence_ids": ["E1", "E2"],
        }
    ],
    "supporting_evidence": [{"claim": "c", "evidence_ids": ["E1"]}],
    "contradicting_evidence": [],
    "missing_information": ["m"],
    "recommended_diagnostic_actions": [
        {
            "action_type": "inspect_run_history",
            "description": "d",
            "rationale": "r",
            "evidence_ids": ["E2"],
        }
    ],
    "outcome": "hypotheses",
}
IDS = {"E1", "E2", "E3"}


def mutate(**ch):
    d = copy.deepcopy(GOOD)
    d.update(ch)
    return d


def test_valid_output_passes_untouched():
    r = validate_output(GOOD, IDS, "run_failed")
    assert (
        r.ok
        and r.unsupported_claims == 0
        and r.output.root_cause_hypotheses[0].supporting_evidence_ids == ["E1", "E2"]
    )


def test_unknown_evidence_id_rejects():
    d = copy.deepcopy(GOOD)
    d["root_cause_hypotheses"][0]["supporting_evidence_ids"] = ["E1", "E9"]
    r = validate_output(d, IDS, "run_failed")
    assert not r.ok and any(v.startswith("unknown_evidence_id") for v in r.violations)
    d = copy.deepcopy(GOOD)
    d["recommended_diagnostic_actions"][0]["evidence_ids"] = [
        "C1"
    ]  # reference ids are not evidence
    assert not validate_output(d, IDS, "run_failed").ok


def test_uncited_claims_are_removed_and_counted_not_rejected():
    d = copy.deepcopy(GOOD)
    d["supporting_evidence"].append({"claim": "no citation", "evidence_ids": []})
    d["contradicting_evidence"].append({"claim": "also none", "evidence_ids": []})
    d["root_cause_hypotheses"].append(
        {
            "statement": "x",
            "confidence_level": "low",
            "confidence_basis": "b",
            "supporting_evidence_ids": [],
        }
    )
    r = validate_output(d, IDS, "run_failed")
    assert r.ok and r.unsupported_claims == 3 and len(r.removed) == 3
    assert len(r.output.root_cause_hypotheses) == 1 and len(r.output.supporting_evidence) == 1


def test_all_hypotheses_unsupported_means_reject():
    d = copy.deepcopy(GOOD)
    d["root_cause_hypotheses"][0]["supporting_evidence_ids"] = []
    r = validate_output(d, IDS, "run_failed")
    assert not r.ok and "no_supported_hypothesis" in r.violations and r.unsupported_claims == 1


def test_action_outside_enum_rejected():
    d = copy.deepcopy(GOOD)
    d["recommended_diagnostic_actions"][0]["action_type"] = "restart_pipeline"
    r = validate_output(d, IDS, "run_failed")
    assert not r.ok and r.violations[0].startswith("schema_invalid")


def test_extra_fields_and_non_objects_rejected():
    assert not validate_output(mutate(extra="x"), IDS, "run_failed").ok
    assert not validate_output("nope", IDS, "run_failed").ok
    assert not validate_output({}, IDS, "run_failed").ok


def test_secret_shaped_and_overlong_strings_rejected():
    d = copy.deepcopy(GOOD)
    d["incident_summary"] = "token sk-test-FAKEFAKEFAKEFAKEFAKE1234 leaked"
    assert "secret_shaped_string" in validate_output(d, IDS, "run_failed").violations
    d = copy.deepcopy(GOOD)
    d["incident_summary"] = "x " * 1500
    assert "over_length_string" in validate_output(d, IDS, "run_failed").violations


def test_too_many_hypotheses_rejected():
    d = copy.deepcopy(GOOD)
    d["root_cause_hypotheses"] = d["root_cause_hypotheses"] * 4
    assert "too_many_hypotheses" in validate_output(d, IDS, "run_failed").violations


def test_connector_unavailable_must_be_observability_scope():
    assert not validate_output(GOOD, IDS, "connector_unavailable").ok
    obs = mutate(scope="observability")
    assert validate_output(obs, IDS, "connector_unavailable").ok
    assert (
        "connector_unavailable_scope_must_be_observability"
        in validate_output(GOOD, IDS, "connector_unavailable").violations
    )


def test_abstention_consistency():
    ok = mutate(outcome="insufficient_evidence", root_cause_hypotheses=[])
    assert validate_output(ok, IDS, "run_failed").ok
    bad = mutate(outcome="insufficient_evidence")
    assert (
        "insufficient_evidence_with_hypotheses"
        in validate_output(bad, IDS, "run_failed").violations
    )


def test_cap_observation_impaired_lowers_ceiling():
    from dataops_ai.intelligence_plane.investigation.confidence import (
        confidence_cap,
        observation_impaired,
    )

    blocks = [{"type": "sync_state", "text": "consecutive_poll_failures=3 last_poll_error='x'"}]
    assert observation_impaired(blocks)
    assert not observation_impaired([{"type": "sync_state", "text": "consecutive_poll_failures=0"}])
    kw = dict(richness="rich", contradictions=0, missing_info=0, citations_validated=True)
    assert confidence_cap("high", observation_impaired=True, **kw).level == "low"
    assert confidence_cap("high", **kw).level == "high"
