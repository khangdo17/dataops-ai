"""Incident read + operator-transition endpoints (docs/PHASE3_CONTRACT.md section 6).

Reads go through ``data_plane/repository/incidents``; writes call the control-plane lifecycle
service (state + audit event in one transaction, committed here). ``dedup_key`` is never exposed.
"""

from __future__ import annotations

import base64
import binascii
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
)
from dataops_ai.api.errors import AppError
from dataops_ai.api.routers.common import decode_cursor, encode_cursor, get_now
from dataops_ai.api.schemas.incidents import (
    CommentIn,
    EventOut,
    IncidentOut,
    ReasonIn,
    ResolveIn,
)
from dataops_ai.api.schemas.observability import Page
from dataops_ai.control_plane.incidents import service
from dataops_ai.data_plane.repository import incidents as incidents_repo

router = APIRouter(prefix="/incidents", tags=["incidents"])

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
TERMINAL = ("resolved", "closed_no_action")

CONFLICT_MESSAGES = {
    "INCIDENT_STATE_CONFLICT": "The incident is not in a state that allows this action.",
    "ALREADY_ACKNOWLEDGED": "The incident is already acknowledged.",
    "CONDITION_NOT_CLEARED": (
        "The detector has not observed the condition clear; use manual_override with a reason."
    ),
    "RESOLUTION_METHOD_UNAVAILABLE": "This resolution method is not available yet.",
    "RESOLUTION_REASON_REQUIRED": "A non-empty resolution_reason is required.",
    "RECOVERY_SCOPE_REQUIRED": "Overriding a failed validation needs the recovery:execute scope.",
}


def allowed_actions(incident, role: str) -> list[str]:
    """Informational only: the server re-validates every transition."""
    if role not in ("operator", "admin"):
        return []
    if incident.lifecycle_state in TERMINAL:
        return ["comment", "reopen"]
    actions = ["comment"]
    actions.append("unacknowledge" if incident.acknowledged_at is not None else "acknowledge")
    state = incident.lifecycle_state
    if state in ("recovery_proposed", "recovery_approved"):
        return actions  # decide on the recovery action first
    if state == "recovery_executing":
        return [*actions, "resolve"]
    return [*actions, "resolve", "close_no_action"]


def _out(view: incidents_repo.IncidentView, role: str) -> IncidentOut:
    incident = view.incident
    return IncidentOut(
        id=incident.id,
        pipeline_id=incident.pipeline_id,
        pipeline_slug=view.pipeline_slug,
        is_simulated=incident.is_simulated,
        type=incident.type,
        severity=incident.severity,
        status=incident.status,
        lifecycle_state=incident.lifecycle_state,
        triggering_pipeline_run_id=incident.triggering_pipeline_run_id,
        summary=incident.summary,
        evidence=incident.evidence,
        detected_at=incident.detected_at,
        resolved_at=incident.resolved_at,
        acknowledged_by_id=incident.acknowledged_by,
        acknowledged_at=incident.acknowledged_at,
        condition_cleared_at=incident.condition_cleared_at,
        allowed_actions=allowed_actions(incident, role),
    )


def _encode_seq(seq: int) -> str:
    return base64.urlsafe_b64encode(f"s:{seq}".encode()).decode().rstrip("=")


def _decode_seq(cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode((cursor + "=" * (-len(cursor) % 4)).encode()).decode()
        prefix, _, num = raw.partition(":")
        if prefix != "s":
            raise ValueError
        return int(num)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise AppError(
            422, "VALIDATION_ERROR", "Invalid cursor.", {"errors": [{"loc": ["query", "cursor"]}]}
        ) from None


def _not_found() -> AppError:
    return AppError(404, "INCIDENT_NOT_FOUND", "Incident not found.")


def _load(session: Session, incident_id: uuid.UUID):
    incident = incidents_repo.get_incident(session, incident_id)
    if incident is None:
        raise _not_found()
    return incident


@router.get("", response_model=Page[IncidentOut])
def list_incidents(
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("viewer")),
    pipeline_id: uuid.UUID | None = None,
    lifecycle_state: str | None = None,
    status: Literal["open", "acknowledged", "resolved"] | None = None,
    severity: Literal["info", "warning", "critical"] | None = None,
    type: str | None = None,  # noqa: A002 - public query parameter name
    open_only: bool = False,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> Page[IncidentOut]:
    filters = incidents_repo.IncidentFilters(
        pipeline_id=pipeline_id,
        lifecycle_state=lifecycle_state,
        status=status,
        severity=severity,
        type=type,
        open_only=open_only,
    )
    after = decode_cursor(cursor) if cursor else None
    rows = incidents_repo.list_incidents(session, filters=filters, cursor=after, limit=limit + 1)
    page, more = rows[:limit], len(rows) > limit
    next_cursor = (
        encode_cursor(page[-1].incident.detected_at, page[-1].incident.id)
        if more and page
        else None
    )
    return Page[IncidentOut](items=[_out(v, operator.role) for v in page], next_cursor=next_cursor)


@router.get("/{incident_id}", response_model=IncidentOut)
def get_incident(
    incident_id: uuid.UUID,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("viewer")),
) -> IncidentOut:
    return _out(_load(session, incident_id), operator.role)


@router.get("/{incident_id}/timeline", response_model=Page[EventOut])
def get_timeline(
    incident_id: uuid.UUID,
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> Page[EventOut]:
    _load(session, incident_id)
    after = _decode_seq(cursor) if cursor else None
    rows = incidents_repo.list_events(session, incident_id, cursor=after, limit=limit + 1)
    page, more = rows[:limit], len(rows) > limit
    next_cursor = _encode_seq(page[-1].seq) if more and page else None
    return Page[EventOut](
        items=[
            EventOut(
                id=e.id,
                actor=e.actor,
                event_type=e.event_type,
                from_state=e.from_state,
                to_state=e.to_state,
                detail=e.detail,
                occurred_at=e.occurred_at,
            )
            for e in page
        ],
        next_cursor=next_cursor,
    )


def _transition(session: Session, operator: Operator, incident_id: uuid.UUID, call) -> IncidentOut:
    """Run one service call; commit on success, roll back and map domain errors otherwise."""
    try:
        call()
        session.commit()
    except service.IncidentNotFound:
        session.rollback()
        raise _not_found() from None
    except service.TransitionConflict as e:
        session.rollback()
        code = getattr(e, "code", "INCIDENT_STATE_CONFLICT")
        status = 403 if code == "RECOVERY_SCOPE_REQUIRED" else 409
        raise AppError(status, code, CONFLICT_MESSAGES.get(code, str(e))) from None
    except service.ValidationFailed as e:
        session.rollback()
        code = getattr(e, "code", "RESOLUTION_REASON_REQUIRED")
        raise AppError(400, code, CONFLICT_MESSAGES.get(code, str(e))) from None
    except BaseException:
        session.rollback()
        raise
    return _out(_load(session, incident_id), operator.role)


@router.post("/{incident_id}/comments", response_model=IncidentOut)
def add_comment(
    incident_id: uuid.UUID,
    body: CommentIn,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> IncidentOut:
    return _transition(
        session,
        operator,
        incident_id,
        lambda: service.add_comment(session, incident_id, operator.id, now, text=body.text),
    )


@router.post("/{incident_id}/acknowledge", response_model=IncidentOut)
def acknowledge(
    incident_id: uuid.UUID,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> IncidentOut:
    return _transition(
        session,
        operator,
        incident_id,
        lambda: service.acknowledge(session, incident_id, operator.id, now),
    )


@router.post("/{incident_id}/unacknowledge", response_model=IncidentOut)
def unacknowledge(
    incident_id: uuid.UUID,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> IncidentOut:
    return _transition(
        session,
        operator,
        incident_id,
        lambda: service.unacknowledge(session, incident_id, operator.id, now),
    )


@router.post("/{incident_id}/resolve", response_model=IncidentOut)
def resolve(
    incident_id: uuid.UUID,
    body: ResolveIn,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> IncidentOut:
    return _transition(
        session,
        operator,
        incident_id,
        lambda: service.resolve(
            session,
            incident_id,
            operator.id,
            now,
            resolution_method=body.resolution_method,
            resolution_reason=body.resolution_reason,
            recovery_scope=RECOVERY_EXECUTE_SCOPE in operator.scopes,
        ),
    )


@router.post("/{incident_id}/close-no-action", response_model=IncidentOut)
def close_no_action(
    incident_id: uuid.UUID,
    body: ReasonIn | None = None,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> IncidentOut:
    reason = body.reason if body else None
    return _transition(
        session,
        operator,
        incident_id,
        lambda: service.close_no_action(session, incident_id, operator.id, now, reason=reason),
    )


@router.post("/{incident_id}/reopen", response_model=IncidentOut)
def reopen(
    incident_id: uuid.UUID,
    body: ReasonIn | None = None,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> IncidentOut:
    reason = body.reason if body else None
    return _transition(
        session,
        operator,
        incident_id,
        lambda: service.reopen(session, incident_id, operator.id, now, reason=reason),
    )
