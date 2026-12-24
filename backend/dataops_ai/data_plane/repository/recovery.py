"""Recovery persistence (sole SQL issuer). Callers own the transaction."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import (
    ACTIVE_ACTION_STATUSES,
    Investigation,
    Pipeline,
    PipelineRun,
    PipelineRunSourceResult,
    RecoveryAction,
    RecoveryAuditEvent,
    Source,
    SyncState,
)


def lock_action(session: Session, action_id: uuid.UUID) -> RecoveryAction | None:
    return session.scalar(
        select(RecoveryAction)
        .where(RecoveryAction.id == action_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def get_action(session: Session, action_id: uuid.UUID) -> RecoveryAction | None:
    return session.get(RecoveryAction, action_id)


def list_for_incident(session: Session, incident_id: uuid.UUID) -> list[RecoveryAction]:
    return list(
        session.scalars(
            select(RecoveryAction)
            .where(RecoveryAction.incident_id == incident_id)
            .order_by(RecoveryAction.proposed_at.desc(), RecoveryAction.id)
        )
    )


def list_recent(
    session: Session, *, status: str | None = None, limit: int = 50
) -> list[tuple[RecoveryAction, str]]:
    stmt = select(RecoveryAction, Pipeline.slug).join(
        Pipeline, Pipeline.id == RecoveryAction.pipeline_id
    )
    if status:
        stmt = stmt.where(RecoveryAction.status == status)
    stmt = stmt.order_by(RecoveryAction.proposed_at.desc(), RecoveryAction.id).limit(limit)
    return [(a, slug) for a, slug in session.execute(stmt).all()]


def active_action(session: Session, incident_id: uuid.UUID) -> RecoveryAction | None:
    return session.scalar(
        select(RecoveryAction)
        .where(
            RecoveryAction.incident_id == incident_id,
            RecoveryAction.status.in_(ACTIVE_ACTION_STATUSES),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def add_audit(
    session: Session,
    action: RecoveryAction,
    *,
    from_status: str | None,
    actor: str,
    now: datetime,
    detail: dict[str, Any] | None = None,
) -> None:
    session.add(
        RecoveryAuditEvent(
            recovery_action_id=action.id,
            pipeline_id=action.pipeline_id,
            is_simulated=action.is_simulated,
            from_status=from_status,
            to_status=action.status,
            actor=actor,
            occurred_at=now,
            detail=detail or {},
        )
    )
    session.flush()


def list_audit(session: Session, action_id: uuid.UUID) -> list[RecoveryAuditEvent]:
    return list(
        session.scalars(
            select(RecoveryAuditEvent)
            .where(RecoveryAuditEvent.recovery_action_id == action_id)
            .order_by(RecoveryAuditEvent.seq)
        )
    )


def investigation_belongs_to(
    session: Session, investigation_id: uuid.UUID, incident_id: uuid.UUID
) -> bool:
    inv = session.get(Investigation, investigation_id)
    return inv is not None and inv.incident_id == incident_id


def get_pipeline(session: Session, pipeline_id: uuid.UUID) -> Pipeline | None:
    return session.get(Pipeline, pipeline_id)


def get_sync(session: Session, pipeline_id: uuid.UUID) -> SyncState | None:
    return session.get(SyncState, pipeline_id, populate_existing=True)


def source_statuses(session: Session, run_id: uuid.UUID) -> dict[str, str]:
    rows = session.execute(
        select(Source.key, PipelineRunSourceResult.status)
        .join(Source, Source.id == PipelineRunSourceResult.source_id)
        .where(PipelineRunSourceResult.pipeline_run_id == run_id)
    ).all()
    return dict(rows)


def latest_closed_run_since(
    session: Session, pipeline_id: uuid.UUID, since: datetime
) -> PipelineRun | None:
    return session.scalar(
        select(PipelineRun)
        .where(
            PipelineRun.pipeline_id == pipeline_id,
            PipelineRun.started_at > since,
            PipelineRun.normalized_status.notin_(("running", "stuck")),
        )
        .order_by(PipelineRun.started_at.desc(), PipelineRun.id)
        .limit(1)
    )


def close_run_manually(session: Session, run_id: uuid.UUID, now: datetime) -> bool:
    run = session.get(PipelineRun, run_id)
    if run is None or run.normalized_status != "stuck" or run.manually_closed_at is not None:
        return False
    run.manually_closed_at = now
    session.flush()
    return True
