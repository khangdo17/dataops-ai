"""Failure Simulation Lab: synthetic facts in, the real detector rules and lifecycle out.

Each simulation gets its own ``sim_`` pipeline, so runs never interfere. Cleanup closes the
incidents instead of deleting rows: incidents and audit events are append-only (ADR 0013).
This package never imports collectors (rule R4).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from dataops_ai.control_plane.detection import rules as detection_rules
from dataops_ai.control_plane.detection.runner import load_config, load_facts
from dataops_ai.control_plane.incidents import lifecycle as lc
from dataops_ai.control_plane.incidents.service import TransitionConflict, ValidationFailed
from dataops_ai.control_plane.recovery import service as recovery
from dataops_ai.control_plane.simulation.scenarios import SCENARIOS, TEMPLATES
from dataops_ai.data_plane.models import Pipeline, SimulationRun
from dataops_ai.data_plane.repository import detection as detection_repo
from dataops_ai.data_plane.repository import simulation as repo

MAX_ACTIVE = 20


class SimulationNotFound(Exception):  # noqa: N818
    pass


def _write_facts(session: Session, pipeline: Pipeline, scenario_key: str, now: datetime) -> None:
    step = timedelta(seconds=pipeline.declared_schedule_interval_seconds)
    keys = repo.source_keys(session, pipeline.id)
    ok = dict.fromkeys(keys, "succeeded")
    one_bad = {**ok, keys[0]: "failed"}

    def run(status: str, ago: float, sources=None, **extra) -> None:
        repo.add_run(
            session,
            pipeline,
            status=status,
            started_at=now - step * ago,
            source_statuses=ok if sources is None else sources,
            **extra,
        )

    # where the healthy history stops, in intervals before now
    last_healthy = {"freshness_sla_breach": 10.0, "partial_failure_streak": 4.0}.get(
        scenario_key, 2.0
    )
    for i in range(8, 0, -1):
        run("succeeded", last_healthy + i - 1, duration_seconds=60 + (i * 7) % 40)

    failures = 0
    if scenario_key == "pipeline_failure":
        run("failed", 0.5, one_bad, error_summary=f"simulated: {keys[0]} returned HTTP 503")
    elif scenario_key == "stuck_run":
        run("stuck", 1.5, dict.fromkeys(keys, "running"), raw_status="running")
    elif scenario_key == "partial_failure_streak":
        for ago in (3.0, 2.0, 1.0):
            run("partial", ago, one_bad, error_summary=f"simulated: {keys[0]} returned no rows")
    elif scenario_key == "schema_drift":
        run("unknown", 0.5, dict.fromkeys(keys, "unknown"), raw_status="degraded_v2")
    elif scenario_key == "connector_unavailable":
        failures = pipeline.connector_unavailable_threshold
    repo.set_observation(
        session,
        pipeline,
        failures=failures,
        last_success_at=now - (step * 2 if failures else timedelta(minutes=1)),
    )


def start(
    session: Session,
    operator_id: uuid.UUID,
    now: datetime,
    *,
    scenario_key: str,
    template_key: str,
) -> SimulationRun:
    """Create a synthetic pipeline with a fault and run detection on it. Caller commits."""
    scenario = SCENARIOS.get(scenario_key)
    template = TEMPLATES.get(template_key)
    if scenario is None or template is None:
        raise ValidationFailed("UNKNOWN_SCENARIO", "unknown scenario or pipeline template")
    if repo.count_active(session) >= MAX_ACTIVE:
        raise TransitionConflict(
            "SIMULATION_LIMIT", f"clean up a simulation first (limit {MAX_ACTIVE})"
        )
    pipeline = repo.create_pipeline(
        session,
        slug=f"sim_{template_key}_{uuid.uuid4().hex[:8]}",
        display_name=f"[Simulated] {template.display_name}",
        interval_seconds=template.interval_seconds,
        sources=template.sources,
        now=now,
    )
    _write_facts(session, pipeline, scenario_key, now)
    locked = detection_repo.lock_pipeline(session, pipeline.id, simulated=True)
    cfg = load_config(session)
    evaluation = detection_rules.evaluate(load_facts(session, locked, cfg, now), cfg, now)
    lc.apply_evaluation(session, pipeline.id, evaluation, now, is_simulated=True)
    incident_id = repo.incident_of_type(session, pipeline.id, scenario.incident_type)
    if incident_id is None:
        raise TransitionConflict(
            "DETECTION_RULE_DISABLED", f"the {scenario.incident_type} rule did not fire"
        )
    return repo.add_simulation_run(
        session,
        scenario_key=scenario_key,
        pipeline_id=pipeline.id,
        status="completed",
        started_by=operator_id,
        started_at=now,
        resulting_incident_id=incident_id,
    )


def cleanup(
    session: Session, run_id: uuid.UUID, operator_id: uuid.UUID, now: datetime
) -> SimulationRun:
    row = repo.get_simulation_run(session, run_id)
    if row is None:
        raise SimulationNotFound(str(run_id))
    if row.status == "cleaned_up":
        return row
    actor = lc.human_actor(operator_id)
    for incident_id in repo.open_incident_ids(session, row.pipeline_id):
        incident = lc.lock_incident(session, incident_id)
        if lc.is_terminal(incident):
            continue
        recovery.retire_stale(session, incident, actor, now)
        lc.resolve(
            session,
            incident,
            actor=actor,
            now=now,
            detail={"reason": "simulation cleanup"},
            to_state="closed_no_action",
            event_type="closed_no_action",
        )
    row.status, row.cleaned_up_at = "cleaned_up", now
    session.flush()
    return row
