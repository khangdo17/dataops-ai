"""Recovery endpoints (docs/API_SPEC.md 4.7, ADR 0013).

Every step is a separate request by an authenticated human. ``execute`` also needs the
``recovery:execute`` scope. Nothing here reaches an upstream system.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from dataops_ai.api.auth.security import (
    RECOVERY_EXECUTE_SCOPE,
    Operator,
    get_db,
    require_role,
    require_scope,
)
from dataops_ai.api.errors import AppError
from dataops_ai.api.routers.common import get_now
from dataops_ai.api.schemas.recovery import (
    AuditEventOut,
    ExecuteIn,
    ProposeIn,
    RecommendationOut,
    RecommendationsOut,
    RecoveryActionOut,
    RejectIn,
)
from dataops_ai.control_plane.incidents import service as incidents
from dataops_ai.control_plane.recovery import service
from dataops_ai.data_plane.repository import incidents as incidents_repo
from dataops_ai.data_plane.repository import recovery as repo

router = APIRouter(tags=["recovery"])

_MESSAGES = {
    "INCIDENT_STATE_CONFLICT": "The incident is not in a state that allows this action.",
    "ACTION_STATE_CONFLICT": "The recovery action is not in a state that allows this step.",
    "RUN_NOT_STUCK": "The target run is no longer stuck.",
}


def _out(action, slug: str | None = None) -> RecoveryActionOut:
    data = {
        name: getattr(action, name)
        for name in RecoveryActionOut.model_fields
        if name != "pipeline_slug"
    }
    return RecoveryActionOut(pipeline_slug=slug, **data)


def commit(session: Session, call):
    """Run one service call; commit on success, roll back and map domain errors otherwise."""
    try:
        result = call()
        session.commit()
        return result
    except incidents.IncidentNotFound:
        session.rollback()
        raise AppError(404, "INCIDENT_NOT_FOUND", "Incident not found.") from None
    except service.ActionNotFound:
        session.rollback()
        raise AppError(404, "NOT_FOUND", "Recovery action not found.") from None
    except incidents.TransitionConflict as e:
        session.rollback()
        raise AppError(409, e.code, _MESSAGES.get(e.code, str(e))) from None
    except incidents.ValidationFailed as e:
        session.rollback()
        raise AppError(400, e.code, str(e)) from None
    except BaseException:
        session.rollback()
        raise


def _incident(session: Session, incident_id: uuid.UUID):
    view = incidents_repo.get_incident(session, incident_id)
    if view is None:
        raise AppError(404, "INCIDENT_NOT_FOUND", "Incident not found.")
    return view


def _action(session: Session, action_id: uuid.UUID):
    action = repo.get_action(session, action_id)
    if action is None:
        raise AppError(404, "NOT_FOUND", "Recovery action not found.")
    return action


@router.get("/incidents/{incident_id}/recovery-recommendations", response_model=RecommendationsOut)
def get_recommendations(
    incident_id: uuid.UUID,
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
) -> RecommendationsOut:
    incident = _incident(session, incident_id).incident
    return RecommendationsOut(
        incident_id=incident.id,
        can_propose=incident.lifecycle_state in service.PROPOSABLE_FROM,
        affected_source_keys=service.affected_sources(session, incident),
        items=[RecommendationOut(**vars(r)) for r in service.recommendations(session, incident)],
    )


@router.get("/incidents/{incident_id}/recovery-actions", response_model=list[RecoveryActionOut])
def list_for_incident(
    incident_id: uuid.UUID,
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
) -> list[RecoveryActionOut]:
    view = _incident(session, incident_id)
    return [_out(a, view.pipeline_slug) for a in repo.list_for_incident(session, incident_id)]


@router.post(
    "/incidents/{incident_id}/recovery-actions",
    response_model=RecoveryActionOut,
    status_code=201,
)
def propose(
    incident_id: uuid.UUID,
    body: ProposeIn,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> RecoveryActionOut:
    action = commit(
        session,
        lambda: service.propose(
            session,
            incident_id,
            operator.id,
            now,
            action_type=body.action_type,
            affected_source_keys=body.affected_source_keys,
            source_investigation_id=body.source_investigation_id,
            simulated_outcome=body.simulated_outcome,
        ),
    )
    return _out(action)


@router.get("/recovery-actions", response_model=list[RecoveryActionOut])
def list_recent(
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
    status: Literal["proposed", "approved", "rejected", "executing", "validated", "failed"]
    | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[RecoveryActionOut]:
    return [_out(a, slug) for a, slug in repo.list_recent(session, status=status, limit=limit)]


@router.get("/recovery-actions/{action_id}", response_model=RecoveryActionOut)
def get_action(
    action_id: uuid.UUID,
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
) -> RecoveryActionOut:
    return _out(_action(session, action_id))


@router.get("/recovery-actions/{action_id}/audit", response_model=list[AuditEventOut])
def get_audit(
    action_id: uuid.UUID,
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
) -> list[AuditEventOut]:
    _action(session, action_id)
    return [
        AuditEventOut(**{n: getattr(e, n) for n in AuditEventOut.model_fields})
        for e in repo.list_audit(session, action_id)
    ]


@router.post("/recovery-actions/{action_id}/approve", response_model=RecoveryActionOut)
def approve(
    action_id: uuid.UUID,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> RecoveryActionOut:
    return _out(commit(session, lambda: service.approve(session, action_id, operator.id, now)))


@router.post("/recovery-actions/{action_id}/reject", response_model=RecoveryActionOut)
def reject(
    action_id: uuid.UUID,
    body: RejectIn,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> RecoveryActionOut:
    return _out(
        commit(
            session,
            lambda: service.reject(session, action_id, operator.id, now, reason=body.reason),
        )
    )


@router.post("/recovery-actions/{action_id}/execute", response_model=RecoveryActionOut)
def execute(
    action_id: uuid.UUID,
    body: ExecuteIn | None = None,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_scope(RECOVERY_EXECUTE_SCOPE)),
    now: datetime = Depends(get_now),
) -> RecoveryActionOut:
    attestation = body.attestation if body else None
    return _out(
        commit(
            session,
            lambda: service.execute(session, action_id, operator.id, now, attestation=attestation),
        )
    )


@router.post("/recovery-actions/{action_id}/validate", response_model=RecoveryActionOut)
def validate(
    action_id: uuid.UUID,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> RecoveryActionOut:
    return _out(commit(session, lambda: service.validate(session, action_id, operator.id, now)))
