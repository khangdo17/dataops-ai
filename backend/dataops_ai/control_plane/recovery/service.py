"""Propose -> approve -> execute -> validate, each a separate human-gated step (ADR 0013).

Nothing here calls an upstream system. ``advisory_retry`` records an attestation that a human
ran the retry outside DataOps AI; ``force_finalize_stuck_run`` marks DataOps AI's own run row;
simulated actions only write synthetic rows. Every function locks the incident row first,
writes state, incident event and audit event in the caller's transaction and never commits.
The AI plane has no import path to this package (rule R6).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from dataops_ai.control_plane.detection import rules as detection_rules
from dataops_ai.control_plane.detection.runner import load_config, load_facts
from dataops_ai.control_plane.incidents import lifecycle as lc
from dataops_ai.control_plane.incidents.service import (
    IncidentNotFound,
    TransitionConflict,
    ValidationFailed,
)
from dataops_ai.control_plane.recovery.actions import mock_action
from dataops_ai.control_plane.recovery.recommend import Recommendation, recommend
from dataops_ai.data_plane.models import Incident, Pipeline, RecoveryAction
from dataops_ai.data_plane.repository import detection as detection_repo
from dataops_ai.data_plane.repository import recovery as repo

PROPOSABLE_FROM = (
    "detected",
    "reopened",
    "investigating",
    "root_cause_identified",
    "recovery_failed",
)
HEALTHY_SOURCE = ("succeeded", "skipped")
# incidents about a specific run; the others are validated by freshness / observation
SOURCE_SCOPED_TYPES = ("run_failed", "run_stuck", "run_partial_streak")
TEXT_MAX = 1000
GRACE_INTERVALS = 2


class ActionNotFound(Exception):  # noqa: N818
    pass


def _text(value: str | None, code: str) -> str:
    text = (value or "").strip()
    if len(text) > TEXT_MAX:
        raise ValidationFailed(code, f"text exceeds {TEXT_MAX} characters")
    return text


def _incident(session: Session, incident_id: uuid.UUID) -> Incident:
    incident = lc.lock_incident(session, incident_id)
    if incident is None:
        raise IncidentNotFound(str(incident_id))
    return incident


def _move(
    session: Session,
    incident: Incident,
    to_state: str,
    action: RecoveryAction,
    actor: str,
    now: datetime,
) -> None:
    previous = incident.lifecycle_state
    incident.lifecycle_state = to_state
    session.flush()
    lc.event(
        session,
        incident,
        actor=actor,
        event_type="action_taken",
        now=now,
        from_state=previous,
        to_state=to_state,
        detail={
            "recovery_action_id": str(action.id),
            "action_type": action.action_type,
            "action_status": action.status,
            "validation_result": action.validation_result,
        },
    )


def _set_status(
    session: Session,
    action: RecoveryAction,
    status: str,
    actor: str,
    now: datetime,
    detail: dict | None = None,
) -> None:
    previous = action.status
    action.status = status
    session.flush()
    repo.add_audit(session, action, from_status=previous, actor=actor, now=now, detail=detail)


def recommendations(session: Session, incident: Incident) -> list[Recommendation]:
    pipeline = repo.get_pipeline(session, incident.pipeline_id)
    return recommend(
        incident.type,
        slug=pipeline.slug,
        repo_url=pipeline.repo_url,
        simulated=incident.is_simulated,
    )


def affected_sources(session: Session, incident: Incident) -> list[str]:
    """Unhealthy sources of the triggering run, frozen onto the action at propose time."""
    if incident.type not in SOURCE_SCOPED_TYPES or incident.triggering_pipeline_run_id is None:
        return []
    statuses = repo.source_statuses(session, incident.triggering_pipeline_run_id)
    return sorted(k for k, v in statuses.items() if v not in HEALTHY_SOURCE)


def retire_stale(session: Session, incident: Incident, actor: str, now: datetime) -> None:
    """Close an action left active when the incident moved on without it."""
    stale = repo.active_action(session, incident.id)
    if stale is None:
        return
    status = "failed" if stale.status == "executing" else "rejected"
    if status == "rejected":
        stale.rejected_at, stale.rejection_reason = now, "superseded"
    _set_status(session, stale, status, actor, now, {"reason": "superseded"})


def propose(
    session: Session,
    incident_id: uuid.UUID,
    operator_id: uuid.UUID,
    now: datetime,
    *,
    action_type: str,
    affected_source_keys: list[str] | None = None,
    source_investigation_id: uuid.UUID | None = None,
    simulated_outcome: str | None = None,
) -> RecoveryAction:
    incident = _incident(session, incident_id)
    if incident.lifecycle_state not in PROPOSABLE_FROM:
        raise TransitionConflict(
            "INCIDENT_STATE_CONFLICT",
            f"cannot propose a recovery while the incident is {incident.lifecycle_state}",
        )
    options = {r.action_type: r for r in recommendations(session, incident)}
    if action_type not in options:
        raise ValidationFailed("ACTION_NOT_APPLICABLE", "action does not apply to this incident")
    if simulated_outcome is not None:
        if not incident.is_simulated:
            raise ValidationFailed("NOT_SIMULATED", "simulated_outcome needs a simulated incident")
        if simulated_outcome not in mock_action.OUTCOMES:
            raise ValidationFailed("INVALID_OUTCOME", "simulated_outcome must be recover or fail")
    if source_investigation_id is not None and not repo.investigation_belongs_to(
        session, source_investigation_id, incident.id
    ):
        raise ValidationFailed("INVESTIGATION_MISMATCH", "investigation is not for this incident")
    affected = (
        [] if action_type == "force_finalize_stuck_run" else affected_sources(session, incident)
    )
    if affected_source_keys is not None:
        if not affected_source_keys or not set(affected_source_keys) <= set(affected):
            raise ValidationFailed(
                "INVALID_SOURCE_KEYS", "source keys may only narrow the affected sources"
            )
        affected = sorted(set(affected_source_keys))
    actor = lc.human_actor(operator_id)
    retire_stale(session, incident, actor, now)
    option = options[action_type]
    action = RecoveryAction(
        incident_id=incident.id,
        pipeline_id=incident.pipeline_id,
        is_simulated=incident.is_simulated,
        action_type=action_type,
        status="proposed",
        proposed_by=actor,
        source_investigation_id=source_investigation_id,
        target_run_id=incident.triggering_pipeline_run_id,
        affected_source_keys=affected,
        params={"simulated_outcome": simulated_outcome} if simulated_outcome else {},
        deep_link=option.deep_link,
        copyable_command=option.copyable_command,
        rationale=option.rationale,
        proposed_at=now,
        created_at=now,
    )
    session.add(action)
    session.flush()
    session.refresh(action, ["executor"])
    repo.add_audit(session, action, from_status=None, actor=actor, now=now)
    _move(session, incident, "recovery_proposed", action, actor, now)
    return action


def _locked(
    session: Session, action_id: uuid.UUID, expected: tuple[str, ...]
) -> tuple[Incident, RecoveryAction]:
    """Incident row first, then the action: one lock order for every writer."""
    found = repo.get_action(session, action_id)
    if found is None:
        raise ActionNotFound(str(action_id))
    incident = _incident(session, found.incident_id)
    action = repo.lock_action(session, action_id)
    if lc.is_terminal(incident):
        raise TransitionConflict("INCIDENT_STATE_CONFLICT", "the incident is already closed")
    if action.status not in expected:
        raise TransitionConflict("ACTION_STATE_CONFLICT", f"the action is {action.status}")
    return incident, action


def approve(
    session: Session, action_id: uuid.UUID, operator_id: uuid.UUID, now: datetime
) -> RecoveryAction:
    incident, action = _locked(session, action_id, ("proposed",))
    actor = lc.human_actor(operator_id)
    action.approved_at, action.approved_by = now, operator_id
    _set_status(session, action, "approved", actor, now)
    _move(session, incident, "recovery_approved", action, actor, now)
    return action


def reject(
    session: Session,
    action_id: uuid.UUID,
    operator_id: uuid.UUID,
    now: datetime,
    *,
    reason: str,
) -> RecoveryAction:
    text = _text(reason, "REASON_TOO_LONG")
    if not text:
        raise ValidationFailed("REASON_REQUIRED", "a rejection reason is required")
    incident, action = _locked(session, action_id, ("proposed", "approved"))
    actor = lc.human_actor(operator_id)
    action.rejected_at, action.rejected_by, action.rejection_reason = now, operator_id, text
    _set_status(session, action, "rejected", actor, now, {"reason": text})
    _move(session, incident, "detected", action, actor, now)
    return action


def execute(
    session: Session,
    action_id: uuid.UUID,
    operator_id: uuid.UUID,
    now: datetime,
    *,
    attestation: str | None = None,
) -> RecoveryAction:
    """The caller must already have checked the ``recovery:execute`` scope."""
    note = _text(attestation, "ATTESTATION_TOO_LONG")
    incident, action = _locked(session, action_id, ("approved",))
    if action.executor == "human_attestation" and not note:
        raise ValidationFailed(
            "ATTESTATION_REQUIRED", "describe the retry you performed outside DataOps AI"
        )
    if action.executor == "force_finalize" and not (
        action.target_run_id and repo.close_run_manually(session, action.target_run_id, now)
    ):
        raise TransitionConflict("RUN_NOT_STUCK", "the target run is no longer stuck")
    actor = lc.human_actor(operator_id)
    action.executed_at, action.executed_by = now, operator_id
    action.execution_attestation = note or None
    _set_status(session, action, "executing", actor, now, {"executor": action.executor})
    _move(session, incident, "recovery_executing", action, actor, now)
    # Dispatch on the database-stamped executor only (DATA_MODEL 7.4).
    if action.executor == "mock_action":
        pipeline = repo.get_pipeline(session, action.pipeline_id)
        mock_action.run(session, pipeline, action, now)
        _observe_clears(session, pipeline, now + timedelta(seconds=2))
    return action


def _observe_clears(session: Session, pipeline: Pipeline, now: datetime) -> None:
    """Let the real detection rules notice the simulated condition clearing (no new findings)."""
    locked = detection_repo.lock_pipeline(session, pipeline.id, simulated=True)
    cfg = load_config(session)
    evaluation = detection_rules.evaluate(load_facts(session, locked, cfg, now), cfg, now)
    lc.apply_evaluation(
        session,
        pipeline.id,
        detection_rules.Evaluation(evaluation.gate, clears=evaluation.clears),
        now,
        is_simulated=True,
    )


def _check(
    session: Session, incident: Incident, action: RecoveryAction, pipeline: Pipeline, now: datetime
) -> tuple[str, dict]:
    """(validation_result, detail). Reads stored runs only; never polls a connector."""
    if action.action_type == "acknowledge_and_monitor":
        return "not_applicable", {}
    since = action.executed_at
    expired = now - since > timedelta(
        seconds=GRACE_INTERVALS * pipeline.declared_schedule_interval_seconds
    )
    if incident.type == "connector_unavailable":
        sync = repo.get_sync(session, pipeline.id)
        ok = sync is not None and not sync.consecutive_poll_failures
        if ok and sync.last_successful_poll_at and sync.last_successful_poll_at > since:
            return "condition_cleared", {}
        return ("condition_persists" if expired else "pending"), {}
    run = repo.latest_closed_run_since(session, pipeline.id, since)
    keys = list(action.affected_source_keys)
    if keys:
        if run is None:
            return ("no_subsequent_run_observed" if expired else "pending"), {}
        statuses = repo.source_statuses(session, run.id)
        bad = sorted(k for k in keys if statuses.get(k) != "succeeded")
        detail = {
            "checked_source_keys": keys,
            "checked_against_run_id": str(run.id),
            "still_unhealthy": bad,
            "other_unhealthy_sources_in_checked_run": sorted(
                k for k, v in statuses.items() if k not in keys and v not in HEALTHY_SOURCE
            ),
        }
        return ("original_source_still_failing" if bad else "original_source_recovered"), detail
    if run is None:
        return ("still_stale" if expired else "pending"), {}
    detail = {"checked_against_run_id": str(run.id)}
    return (
        "freshness_recovered" if run.normalized_status == "succeeded" else "still_stale"
    ), detail


PASSED = ("original_source_recovered", "freshness_recovered", "condition_cleared")


def validate(
    session: Session, action_id: uuid.UUID, operator_id: uuid.UUID, now: datetime
) -> RecoveryAction:
    """Record a verdict. A passing verdict still needs a human ``resolve``."""
    incident, action = _locked(session, action_id, ("executing",))
    pipeline = repo.get_pipeline(session, action.pipeline_id)
    result, detail = _check(session, incident, action, pipeline, now)
    actor = lc.human_actor(operator_id)
    action.validation_result, action.validation_detail = result, detail
    action.validated_at = now
    if result in ("pending", "not_applicable"):
        repo.add_audit(
            session,
            action,
            from_status=action.status,
            actor=actor,
            now=now,
            detail={"validation_result": result, **detail},
        )
        return action
    passed = result in PASSED
    _set_status(
        session,
        action,
        "validated" if passed else "failed",
        actor,
        now,
        {"validation_result": result, **detail},
    )
    _move(
        session,
        incident,
        "recovery_validated" if passed else "recovery_failed",
        action,
        actor,
        now,
    )
    return action


__all__ = [
    "ActionNotFound",
    "approve",
    "execute",
    "propose",
    "recommendations",
    "reject",
    "retire_stale",
    "validate",
]
