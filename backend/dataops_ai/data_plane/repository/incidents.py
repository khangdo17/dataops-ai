"""Incident persistence (sole SQL issuer for incident / incident_event).

Read functions are consumed by the API (contract section 6); write helpers by
``control_plane/incidents``. Keyset pagination only. Atomic state+audit is guaranteed by the
deferred constraint trigger in migration 0004, not by this module.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import (
    TERMINAL_STATES,
    Incident,
    IncidentEvent,
    Pipeline,
)


@dataclass(frozen=True)
class IncidentFilters:
    pipeline_id: uuid.UUID | None = None
    lifecycle_state: str | None = None
    status: str | None = None
    severity: str | None = None
    type: str | None = None
    open_only: bool = False


@dataclass(frozen=True)
class IncidentView:
    incident: Incident
    pipeline_slug: str


def list_incidents(
    session: Session,
    *,
    filters: IncidentFilters | None = None,
    cursor: tuple[datetime, uuid.UUID] | None = None,
    limit: int = 20,
) -> list[IncidentView]:
    """Ordered ``detected_at DESC, id`` ... keyset ``cursor`` = (detected_at, id) of the last
    row seen. Returns at most ``limit`` rows (callers wanting a next-page flag ask for
    limit+1). Ties on detected_at break by ``id`` ASC, matching the cursor predicate."""
    f = filters or IncidentFilters()
    stmt = select(Incident, Pipeline.slug).join(Pipeline, Pipeline.id == Incident.pipeline_id)
    if f.pipeline_id:
        stmt = stmt.where(Incident.pipeline_id == f.pipeline_id)
    if f.lifecycle_state:
        stmt = stmt.where(Incident.lifecycle_state == f.lifecycle_state)
    if f.status:
        stmt = stmt.where(Incident.status == f.status)
    if f.severity:
        stmt = stmt.where(Incident.severity == f.severity)
    if f.type:
        stmt = stmt.where(Incident.type == f.type)
    if f.open_only:
        stmt = stmt.where(Incident.lifecycle_state.notin_(TERMINAL_STATES))
    if cursor:
        stmt = stmt.where(
            (Incident.detected_at < cursor[0])
            | ((Incident.detected_at == cursor[0]) & (Incident.id > cursor[1]))
        )
    stmt = stmt.order_by(Incident.detected_at.desc(), Incident.id.asc()).limit(limit)
    return [IncidentView(i, slug) for i, slug in session.execute(stmt).all()]


def get_incident(session: Session, incident_id: uuid.UUID) -> IncidentView | None:
    row = session.execute(
        select(Incident, Pipeline.slug)
        .join(Pipeline, Pipeline.id == Incident.pipeline_id)
        .where(Incident.id == incident_id)
    ).first()
    return IncidentView(row[0], row[1]) if row else None


def list_events(
    session: Session,
    incident_id: uuid.UUID,
    cursor: int | None = None,
    limit: int = 50,
) -> list[IncidentEvent]:
    """Timeline ordered by ``seq ASC`` (identity: the total order of events); keyset
    ``cursor`` = ``seq`` of the last row seen."""
    stmt = select(IncidentEvent).where(IncidentEvent.incident_id == incident_id)
    if cursor is not None:
        stmt = stmt.where(IncidentEvent.seq > cursor)
    return list(session.scalars(stmt.order_by(IncidentEvent.seq.asc()).limit(limit)))


def open_incident_counts(session: Session) -> dict[uuid.UUID, int]:
    """Non-terminal incidents per real (non-simulated) pipeline; pipelines with none are absent."""
    rows = session.execute(
        select(Incident.pipeline_id, func.count())
        .where(Incident.is_simulated.is_(False), Incident.lifecycle_state.notin_(TERMINAL_STATES))
        .group_by(Incident.pipeline_id)
    ).all()
    return {pid: n for pid, n in rows}


def add_event(
    session: Session,
    incident: Incident,
    *,
    actor: str,
    event_type: str,
    now: datetime,
    from_state: str | None = None,
    to_state: str | None = None,
    detail: dict[str, Any] | None = None,
) -> IncidentEvent:
    ev = IncidentEvent(
        incident_id=incident.id,
        is_simulated=incident.is_simulated,
        actor=actor,
        event_type=event_type,
        from_state=from_state,
        to_state=to_state,
        detail=detail or {},
        occurred_at=now,
    )
    session.add(ev)
    session.flush()
    return ev
