"""Operator transitions (contract section 5).

Each function locks the incident row ``FOR UPDATE``, validates, then writes state + event in
the CALLER's transaction (the caller commits). Concurrent transitions and the detector
serialize on that row lock: the second caller observes the first one's committed state and,
if its transition is no longer legal, gets ``TransitionConflict``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dataops_ai.control_plane.incidents import lifecycle as lc
from dataops_ai.data_plane.models import Incident

COMMENT_MAX = 2000
REASON_MAX = 1000
RESOLUTION_METHODS = ("system_detected_recovery", "manual_override", "automated_revalidation")
RESOLVABLE_FROM = ("detected", "reopened", "recovery_validated", "recovery_failed")
# a human may override the pending check, never skip the approval (API_SPEC 6 point 5)
OVERRIDE_ONLY_FROM = ("recovery_executing",)


class IncidentNotFound(Exception):  # noqa: N818 - domain name fixed by the contract
    pass


class TransitionConflict(Exception):  # noqa: N818
    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code


class ValidationFailed(Exception):  # noqa: N818
    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code


def _load(session: Session, incident_id: uuid.UUID) -> Incident:
    inc = lc.lock_incident(session, incident_id)
    if inc is None:
        raise IncidentNotFound(str(incident_id))
    return inc


def _require_non_terminal(inc: Incident) -> None:
    if lc.is_terminal(inc):
        raise TransitionConflict(
            "INCIDENT_STATE_CONFLICT", f"incident is {inc.lifecycle_state}; action not allowed"
        )


def add_comment(
    session: Session, incident_id: uuid.UUID, operator_id: uuid.UUID, now: datetime, *, text: str
) -> Incident:
    body = (text or "").strip()
    if not body:
        raise ValidationFailed("COMMENT_REQUIRED", "comment text must not be empty")
    if len(body) > COMMENT_MAX:
        raise ValidationFailed("COMMENT_TOO_LONG", f"comment exceeds {COMMENT_MAX} characters")
    inc = _load(session, incident_id)
    lc.event(
        session,
        inc,
        actor=lc.human_actor(operator_id),
        event_type="comment",
        now=now,
        detail={"text": body},
    )
    return inc


def acknowledge(
    session: Session, incident_id: uuid.UUID, operator_id: uuid.UUID, now: datetime
) -> Incident:
    inc = _load(session, incident_id)
    _require_non_terminal(inc)
    if inc.acknowledged_at is not None:
        raise TransitionConflict("ALREADY_ACKNOWLEDGED", "incident is already acknowledged")
    inc.acknowledged_by = operator_id
    inc.acknowledged_at = now
    inc.status = "acknowledged"
    session.flush()
    lc.event(
        session,
        inc,
        actor=lc.human_actor(operator_id),
        event_type="acknowledged",
        now=now,
        from_state=inc.lifecycle_state,
        to_state=inc.lifecycle_state,
    )
    return inc


def unacknowledge(
    session: Session, incident_id: uuid.UUID, operator_id: uuid.UUID, now: datetime
) -> Incident:
    inc = _load(session, incident_id)
    _require_non_terminal(inc)
    if inc.acknowledged_at is None:
        raise TransitionConflict("INCIDENT_STATE_CONFLICT", "incident is not acknowledged")
    inc.acknowledged_by = None
    inc.acknowledged_at = None
    inc.status = "open"
    session.flush()
    lc.event(
        session,
        inc,
        actor=lc.human_actor(operator_id),
        event_type="unacknowledged",
        now=now,
        from_state=inc.lifecycle_state,
        to_state=inc.lifecycle_state,
    )
    return inc


def resolve(
    session: Session,
    incident_id: uuid.UUID,
    operator_id: uuid.UUID,
    now: datetime,
    *,
    resolution_method: str,
    resolution_reason: str | None = None,
    recovery_scope: bool = False,
) -> Incident:
    if resolution_method not in RESOLUTION_METHODS:
        raise ValidationFailed("INVALID_RESOLUTION_METHOD", "unknown resolution method")
    reason = (resolution_reason or "").strip()
    if len(reason) > REASON_MAX:
        raise ValidationFailed(
            "RESOLUTION_REASON_TOO_LONG", f"resolution_reason exceeds {REASON_MAX} characters"
        )
    if resolution_method == "manual_override" and not reason:
        raise ValidationFailed(
            "RESOLUTION_REASON_REQUIRED", "manual_override requires a resolution_reason"
        )
    inc = _load(session, incident_id)
    if resolution_method == "automated_revalidation":
        if inc.lifecycle_state != "recovery_validated":
            raise TransitionConflict(
                "RESOLUTION_METHOD_UNAVAILABLE",
                "automated_revalidation needs a validated recovery",
            )
    allowed = RESOLVABLE_FROM
    if resolution_method == "manual_override":
        allowed += OVERRIDE_ONLY_FROM
        if inc.lifecycle_state == "recovery_failed" and not recovery_scope:
            raise TransitionConflict(
                "RECOVERY_SCOPE_REQUIRED",
                "overriding a failed validation needs the recovery:execute scope",
            )
    elif inc.lifecycle_state == "recovery_failed":
        raise TransitionConflict(
            "INCIDENT_STATE_CONFLICT", "a failed recovery needs manual_override"
        )
    if inc.lifecycle_state not in allowed:
        raise TransitionConflict(
            "INCIDENT_STATE_CONFLICT", f"cannot resolve an incident in {inc.lifecycle_state}"
        )
    if resolution_method == "system_detected_recovery" and inc.condition_cleared_at is None:
        raise TransitionConflict(
            "CONDITION_NOT_CLEARED", "the detector has not observed the condition clearing"
        )
    detail = {
        "resolution_method": resolution_method,
        "resolution_reason": reason or None,
        "automatic": False,
    }
    lc.resolve(session, inc, actor=lc.human_actor(operator_id), now=now, detail=detail)
    return inc


def close_no_action(
    session: Session,
    incident_id: uuid.UUID,
    operator_id: uuid.UUID,
    now: datetime,
    *,
    reason: str | None = None,
) -> Incident:
    text = (reason or "").strip()
    if len(text) > REASON_MAX:
        raise ValidationFailed("REASON_TOO_LONG", f"reason exceeds {REASON_MAX} characters")
    inc = _load(session, incident_id)
    if inc.lifecycle_state not in RESOLVABLE_FROM:
        raise TransitionConflict(
            "INCIDENT_STATE_CONFLICT", f"cannot close an incident in {inc.lifecycle_state}"
        )
    lc.resolve(
        session,
        inc,
        actor=lc.human_actor(operator_id),
        now=now,
        detail={"reason": text or None},
        to_state="closed_no_action",
        event_type="closed_no_action",
    )
    return inc


def reopen(
    session: Session,
    incident_id: uuid.UUID,
    operator_id: uuid.UUID,
    now: datetime,
    *,
    reason: str | None = None,
) -> Incident:
    text = (reason or "").strip()
    if len(text) > REASON_MAX:
        raise ValidationFailed("REASON_TOO_LONG", f"reason exceeds {REASON_MAX} characters")
    inc = _load(session, incident_id)
    if not lc.is_terminal(inc):
        raise TransitionConflict(
            "INCIDENT_STATE_CONFLICT", f"cannot reopen an incident in {inc.lifecycle_state}"
        )
    if lc.other_open_episode(session, inc) is not None:
        raise TransitionConflict(
            "INCIDENT_STATE_CONFLICT",
            "another open incident of the same type already covers this pipeline",
        )
    try:
        with session.begin_nested():
            lc.reopen(
                session,
                inc,
                actor=lc.human_actor(operator_id),
                now=now,
                detail={"reopened": True, "reason": text or None},
            )
    except IntegrityError as exc:  # a detector opened a competing episode concurrently
        raise TransitionConflict(
            "INCIDENT_STATE_CONFLICT", "a competing open incident of the same type exists"
        ) from exc
    return inc
