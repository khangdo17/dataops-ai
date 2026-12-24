# ruff: noqa: E501
"""Phase 5: simulation -> detection -> recovery -> validation, and the database guarantees."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError, InternalError

from dataops_ai.control_plane.incidents import service as incidents
from dataops_ai.control_plane.recovery import service as recovery
from dataops_ai.control_plane.simulation import service as simulation
from dataops_ai.control_plane.simulation.scenarios import SCENARIOS, TEMPLATES
from dataops_ai.data_plane.repository import simulation as sim_repo

from .conftest import NOW, OPERATOR

LATER = NOW + timedelta(minutes=1)
DB_ERRORS = (IntegrityError, InternalError)


def tx(cp, fn):
    with cp.factory() as session, session.begin():
        result = fn(session)
        session.flush()
        return getattr(result, "id", result)


def start(cp, scenario="pipeline_failure", template="air_quality"):
    run_id = tx(
        cp,
        lambda s: simulation.start(s, OPERATOR, NOW, scenario_key=scenario, template_key=template),
    )
    return run_id, cp.scalar(
        "select resulting_incident_id from simulation_run where id=:i", i=run_id
    )


def state(cp, incident_id):
    return cp.scalar("select lifecycle_state from incident where id=:i", i=incident_id)


def action_row(cp, action_id):
    return cp.q(
        "select status, executor, validation_result, affected_source_keys from recovery_action where id=:i",
        i=action_id,
    )[0]


def drive(cp, incident_id, action_type, outcome=None):
    action = tx(
        cp,
        lambda s: recovery.propose(
            s, incident_id, OPERATOR, NOW, action_type=action_type, simulated_outcome=outcome
        ),
    )
    tx(cp, lambda s: recovery.approve(s, action, OPERATOR, NOW))
    tx(cp, lambda s: recovery.execute(s, action, OPERATOR, NOW))
    tx(cp, lambda s: recovery.validate(s, action, OPERATOR, LATER))
    return action


@pytest.mark.parametrize("template", sorted(TEMPLATES))
@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_every_scenario_raises_exactly_its_incident_on_simulated_rows_only(cp, scenario, template):
    before = cp.scalar("select count(*) from incident where is_simulated = false")
    _, incident = start(cp, scenario, template)
    rows = cp.q(
        "select type, is_simulated from incident where pipeline_id = (select pipeline_id from incident where id=:i)",
        i=incident,
    )
    assert [tuple(r) for r in rows] == [(SCENARIOS[scenario].incident_type, True)]
    assert cp.scalar("select count(*) from incident where is_simulated = false") == before


def test_full_recovery_walkthrough_needs_a_human_to_resolve(cp):
    _, incident = start(cp)
    action = drive(cp, incident, "advisory_retry")
    status, executor, result, keys = action_row(cp, action)
    assert (status, executor, result) == ("validated", "mock_action", "original_source_recovered")
    assert keys == ["google_aq"]
    assert state(cp, incident) == "recovery_validated"
    tx(
        cp,
        lambda s: incidents.resolve(
            s, incident, OPERATOR, LATER, resolution_method="automated_revalidation"
        ),
    )
    assert state(cp, incident) == "resolved"
    audit = [
        r[0]
        for r in cp.q(
            "select to_status from recovery_audit_event where recovery_action_id=:i order by seq",
            i=action,
        )
    ]
    assert audit == ["proposed", "approved", "executing", "validated"]


def test_failed_retry_fails_validation_and_needs_scope_to_override(cp):
    _, incident = start(cp)
    action = drive(cp, incident, "advisory_retry", "fail")
    assert action_row(cp, action)[2] == "original_source_still_failing"
    assert state(cp, incident) == "recovery_failed"
    override = dict(resolution_method="manual_override", resolution_reason="checked by hand")
    with pytest.raises(incidents.TransitionConflict, match="recovery:execute"):
        tx(cp, lambda s: incidents.resolve(s, incident, OPERATOR, LATER, **override))
    tx(
        cp,
        lambda s: incidents.resolve(s, incident, OPERATOR, LATER, recovery_scope=True, **override),
    )
    assert state(cp, incident) == "resolved"


@pytest.mark.parametrize(
    "scenario,action_type,expected",
    [
        ("stuck_run", "force_finalize_stuck_run", "freshness_recovered"),
        ("partial_failure_streak", "advisory_retry", "original_source_recovered"),
        ("freshness_sla_breach", "advisory_retry", "freshness_recovered"),
    ],
)
def test_other_executable_scenarios_validate(cp, scenario, action_type, expected):
    _, incident = start(cp, scenario)
    action = drive(cp, incident, action_type)
    assert action_row(cp, action)[2] == expected


@pytest.mark.parametrize("scenario", ["schema_drift", "connector_unavailable"])
def test_watch_only_incidents_offer_no_retry_and_never_claim_validation(cp, scenario):
    _, incident = start(cp, scenario)
    with pytest.raises(incidents.ValidationFailed):
        tx(cp, lambda s: recovery.propose(s, incident, OPERATOR, NOW, action_type="advisory_retry"))
    action = drive(cp, incident, "acknowledge_and_monitor")
    assert action_row(cp, action)[:3:2] == ("executing", "not_applicable")


def test_execute_without_approval_is_refused_by_service_and_database(cp):
    _, incident = start(cp)
    action = tx(
        cp, lambda s: recovery.propose(s, incident, OPERATOR, NOW, action_type="advisory_retry")
    )
    with pytest.raises(incidents.TransitionConflict):
        tx(cp, lambda s: recovery.execute(s, action, OPERATOR, NOW))
    with pytest.raises(DB_ERRORS):
        cp.q("update recovery_action set status='executing' where id=:i", i=action)
    with pytest.raises(DB_ERRORS):  # a legal transition still needs an approver
        cp.q("update recovery_action set status='approved' where id=:i", i=action)


def test_database_pins_simulation_and_keeps_audit_append_only(cp):
    _, incident = start(cp)
    action = tx(
        cp, lambda s: recovery.propose(s, incident, OPERATOR, NOW, action_type="advisory_retry")
    )
    real = cp.ids["air_quality"]
    with pytest.raises(DB_ERRORS):
        cp.q("update recovery_action set executor='human_attestation' where id=:i", i=action)
    with pytest.raises(DB_ERRORS):  # a simulated incident cannot carry a real-pipeline action
        cp.q(
            "insert into recovery_action (incident_id, pipeline_id, is_simulated, action_type, executor, status, proposed_by, rationale, proposed_at)"
            " values (:i, :p, false, 'advisory_retry', 'x', 'proposed', 'system', 'r', now())",
            i=incident,
            p=real,
        )
    with pytest.raises(DB_ERRORS):
        cp.q("delete from recovery_audit_event")
    with pytest.raises(DB_ERRORS):
        cp.q("update recovery_audit_event set actor='system'")
    with pytest.raises(DB_ERRORS):
        cp.q(
            "insert into simulation_run (scenario_key, pipeline_id, pipeline_is_simulated, status, started_by, started_at)"
            " values ('x', :p, true, 'completed', :o, now())",
            p=real,
            o=OPERATOR,
        )
    with cp.factory() as session, pytest.raises(sim_repo.NotSimulated):
        pipeline = session.get(
            __import__("dataops_ai.data_plane.models", fromlist=["Pipeline"]).Pipeline, real
        )
        sim_repo.set_observation(session, pipeline, failures=1, last_success_at=NOW)


def test_cleanup_closes_incidents_and_keeps_history(cp):
    run_id, incident = start(cp)
    action = tx(
        cp, lambda s: recovery.propose(s, incident, OPERATOR, NOW, action_type="advisory_retry")
    )
    tx(cp, lambda s: simulation.cleanup(s, run_id, OPERATOR, LATER))
    assert state(cp, incident) == "closed_no_action"
    assert action_row(cp, action)[0] == "rejected"
    assert cp.scalar("select count(*) from incident_event where incident_id=:i", i=incident) >= 3
    cp.tick(LATER)  # the scheduled detector ignores simulated pipelines
    assert state(cp, incident) == "closed_no_action"
