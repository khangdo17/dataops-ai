"""Incident state transitions shared by the detector and the operator service.

Every mutation of lifecycle columns is paired with an ``incident_event`` row written through
the same session/transaction; the deferred constraint trigger from migration 0004 is the
database-level backstop (a state change committed without an event fails at COMMIT).
The clock is always injected (``now``); nothing here reads the wall clock.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from dataops_ai.control_plane.detection.rules import Evaluation, Finding
from dataops_ai.data_plane.models import EPISODE_TYPES, TERMINAL_STATES, Incident
from dataops_ai.data_plane.repository import incidents as repo

SYSTEM = "system"
RUN_TRIGGERED_TYPES = ("run_failed", "run_stuck")


def human_actor(operator_id: uuid.UUID) -> str:
    return f"human:{operator_id}"


def is_terminal(incident: Incident) -> bool:
    return incident.lifecycle_state in TERMINAL_STATES


def derive_status(lifecycle_state: str, acknowledged_at: datetime | None) -> str:
    if lifecycle_state in TERMINAL_STATES:
        return "resolved"
    return "acknowledged" if acknowledged_at is not None else "open"


def lock_incident(session: Session, incident_id: uuid.UUID) -> Incident | None:
    """``SELECT ... FOR UPDATE`` on the incident row, refreshing any cached instance."""
    return session.scalar(
        select(Incident)
        .where(Incident.id == incident_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def other_open_episode(session: Session, incident: Incident) -> Incident | None:
    """Another open, uncleared incident of the same pipeline + episode type (the row the
    partial unique index ``ux_incident_one_open_episode`` would collide with)."""
    if incident.type not in EPISODE_TYPES:
        return None
    return session.scalar(
        select(Incident).where(
            Incident.pipeline_id == incident.pipeline_id,
            Incident.type == incident.type,
            Incident.id != incident.id,
            Incident.lifecycle_state.notin_(TERMINAL_STATES),
            Incident.condition_cleared_at.is_(None),
        )
    )


def event(
    session: Session,
    incident: Incident,
    *,
    actor: str,
    event_type: str,
    now: datetime,
    from_state: str | None = None,
    to_state: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    repo.add_event(
        session,
        incident,
        actor=actor,
        event_type=event_type,
        now=now,
        from_state=from_state,
        to_state=to_state,
        detail=detail,
    )


def reopen(
    session: Session,
    incident: Incident,
    *,
    actor: str,
    now: datetime,
    detail: dict[str, Any],
) -> None:
    """terminal -> reopened on the SAME row (same dedup_key). Caller holds the row lock."""
    previous = incident.lifecycle_state
    incident.lifecycle_state = "reopened"
    incident.status = "open"
    incident.resolved_at = None
    incident.acknowledged_by = None
    incident.acknowledged_at = None
    incident.condition_cleared_at = None
    session.flush()
    event(
        session,
        incident,
        actor=actor,
        event_type="reopened",
        now=now,
        from_state=previous,
        to_state="reopened",
        detail=detail,
    )


def resolve(
    session: Session,
    incident: Incident,
    *,
    actor: str,
    now: datetime,
    detail: dict[str, Any],
    to_state: str = "resolved",
    event_type: str = "resolved",
) -> None:
    previous = incident.lifecycle_state
    incident.lifecycle_state = to_state
    incident.status = "resolved"
    incident.resolved_at = now
    session.flush()
    event(
        session,
        incident,
        actor=actor,
        event_type=event_type,
        now=now,
        from_state=previous,
        to_state=to_state,
        detail=detail,
    )


def mark_cleared(
    session: Session, incident: Incident, *, now: datetime, detail: dict[str, Any]
) -> None:
    incident.condition_cleared_at = now
    session.flush()
    event(
        session,
        incident,
        actor=SYSTEM,
        event_type="condition_cleared",
        now=now,
        from_state=incident.lifecycle_state,
        to_state=incident.lifecycle_state,
        detail=detail,
    )


def mark_recurred(
    session: Session, incident: Incident, *, now: datetime, detail: dict[str, Any]
) -> None:
    incident.condition_cleared_at = None
    session.flush()
    event(
        session,
        incident,
        actor=SYSTEM,
        event_type="condition_recurred",
        now=now,
        from_state=incident.lifecycle_state,
        to_state=incident.lifecycle_state,
        detail=detail,
    )


# -- applying detector output (contract section 4.5) ----------------------------------------
@dataclass
class ApplyCounts:
    created: int = 0
    reopened: int = 0
    extended: int = 0
    recurred: int = 0
    cleared: int = 0
    auto_resolved: int = 0

    def add(self, other: ApplyCounts) -> None:
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))


def _open_uncleared_episode(
    session: Session, pipeline_id: uuid.UUID, type_: str
) -> Incident | None:
    return session.scalar(
        select(Incident)
        .where(
            Incident.pipeline_id == pipeline_id,
            Incident.type == type_,
            Incident.lifecycle_state.notin_(TERMINAL_STATES),
            Incident.condition_cleared_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _extend(
    session: Session, incident: Incident, finding: Finding, now: datetime, counts: ApplyCounts
) -> None:
    known = set(incident.evidence.get("known_keys") or []) | {incident.dedup_key}
    if finding.dedup_key in known:
        return
    known.add(finding.dedup_key)
    incident.evidence = {**finding.evidence, "known_keys": sorted(known)}
    session.flush()
    event(
        session,
        incident,
        actor=SYSTEM,
        event_type="episode_extended",
        now=now,
        from_state=incident.lifecycle_state,
        to_state=incident.lifecycle_state,
        detail={"new_key": finding.dedup_key},
    )
    counts.extended += 1


def _apply_finding(
    session: Session,
    pipeline_id: uuid.UUID,
    finding: Finding,
    now: datetime,
    counts: ApplyCounts,
    is_simulated: bool,
) -> None:
    if finding.type in EPISODE_TYPES:
        open_ep = _open_uncleared_episode(session, pipeline_id, finding.type)
        if open_ep is not None:
            if open_ep.dedup_key != finding.dedup_key:
                _extend(session, open_ep, finding, now, counts)
            return
    inserted = session.scalar(
        pg_insert(Incident)
        .values(
            pipeline_id=pipeline_id,
            is_simulated=is_simulated,
            triggering_pipeline_run_id=finding.triggering_run_id,
            type=finding.type,
            dedup_key=finding.dedup_key,
            severity=finding.severity,
            status="open",
            lifecycle_state="detected",
            detected_at=now,
            summary=finding.summary,
            evidence=finding.evidence,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=["pipeline_id", "type", "dedup_key"])
        .returning(Incident.id)
    )
    if inserted is not None:
        inc = lock_incident(session, inserted)
        event(
            session,
            inc,
            actor=SYSTEM,
            event_type="detected",
            now=now,
            to_state="detected",
            detail={"type": finding.type, "severity": finding.severity},
        )
        counts.created += 1
        return
    inc = session.scalar(
        select(Incident)
        .where(
            Incident.pipeline_id == pipeline_id,
            Incident.type == finding.type,
            Incident.dedup_key == finding.dedup_key,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if inc is None:  # pragma: no cover - the conflict row cannot vanish (never deleted)
        return
    if is_terminal(inc):
        # DATA_MODEL 5.3 step 5: same dedup_key fires again on a terminal row => reopen.
        # Run-triggered types (run_failed, run_stuck) never get here by construction: level-
        # triggered re-evaluation of the age window would reopen a closed run every tick, and
        # recurrence of a run problem is a new run = a new key. For them terminal + same key
        # is a no-op. Episode types and schema_drift reopen (a human close while the condition
        # persists is a recurrence of the same unresolved problem; see ADR 0011).
        if inc.type not in RUN_TRIGGERED_TYPES:
            reopen(session, inc, actor=SYSTEM, now=now, detail={"reopened": True})
            counts.reopened += 1
        return
    if inc.condition_cleared_at is not None:
        if other_open_episode(session, inc) is not None:
            return  # a newer episode owns the slot; never fork a duplicate
        mark_recurred(session, inc, now=now, detail={"dedup_key_reappeared": True})
        counts.recurred += 1


def apply_evaluation(
    session: Session,
    pipeline_id: uuid.UUID,
    evaluation: Evaluation,
    now: datetime,
    *,
    is_simulated: bool = False,
) -> ApplyCounts:
    """Apply one pipeline's evaluation inside the caller's transaction (pipeline row locked)."""
    counts = ApplyCounts()
    for finding in evaluation.findings:
        _apply_finding(session, pipeline_id, finding, now, counts, is_simulated)
    for clear in evaluation.clears:
        inc = lock_incident(session, clear.incident_id)
        if inc is None or is_terminal(inc) or inc.condition_cleared_at is not None:
            continue
        mark_cleared(session, inc, now=now, detail={"reason": clear.reason})
        counts.cleared += 1
        if clear.auto_resolve and inc.type == "run_stuck":
            resolve(
                session,
                inc,
                actor=SYSTEM,
                now=now,
                detail={
                    "resolution_method": "system_detected_recovery",
                    "resolution_reason": clear.reason,
                    "automatic": True,
                },
            )
            counts.auto_resolved += 1
    return counts
