"""Synthetic rows for the Failure Simulation Lab (sole SQL issuer).

Every writer refuses a pipeline that is not ``is_simulated``; the composite foreign keys then
make the database refuse a mismatched row even if this check were bypassed. No collector,
connector or credential is reachable from here.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import (
    Pipeline,
    PipelineRun,
    PipelineRunSourceResult,
    SimulationRun,
    Source,
    SyncState,
)


class NotSimulated(RuntimeError):
    """A synthetic write was aimed at a real pipeline."""


def _require_simulated(pipeline: Pipeline) -> None:
    if not pipeline.is_simulated:
        raise NotSimulated(f"pipeline {pipeline.slug} is not simulated")


def create_pipeline(
    session: Session,
    *,
    slug: str,
    display_name: str,
    interval_seconds: int,
    sources: tuple[str, ...],
    now: datetime,
) -> Pipeline:
    pipeline = Pipeline(
        slug=slug,
        display_name=display_name,
        declared_schedule="simulated",
        declared_schedule_interval_seconds=interval_seconds,
        job_timeout_seconds=interval_seconds,
        has_run_id_correlator=False,
        freshness_threshold_seconds=interval_seconds * 6,
        partial_streak_threshold=3,
        connector_unavailable_threshold=3,
        is_simulated=True,
        created_at=now - timedelta(days=30),
    )
    session.add(pipeline)
    session.flush()
    for key in sources:
        session.add(Source(pipeline_id=pipeline.id, key=key, display_name=key))
    session.add(SyncState(pipeline_id=pipeline.id))
    session.flush()
    return pipeline


def set_observation(
    session: Session, pipeline: Pipeline, *, failures: int, last_success_at: datetime
) -> None:
    _require_simulated(pipeline)
    state = session.get(SyncState, pipeline.id)
    state.consecutive_poll_failures = failures
    state.last_successful_poll_at = last_success_at
    state.last_poll_at = last_success_at
    state.last_poll_status = "error" if failures else "ok"
    state.connector_health = "error" if failures else "ok"
    session.flush()


def source_keys(session: Session, pipeline_id: uuid.UUID) -> list[str]:
    return list(
        session.scalars(
            select(Source.key).where(Source.pipeline_id == pipeline_id).order_by(Source.key)
        )
    )


def add_run(
    session: Session,
    pipeline: Pipeline,
    *,
    status: str,
    started_at: datetime,
    source_statuses: dict[str, str],
    raw_status: str | None = None,
    duration_seconds: int = 90,
    error_summary: str | None = None,
) -> PipelineRun:
    _require_simulated(pipeline)
    open_run = status in ("running", "stuck")
    digest = hashlib.sha256(
        json.dumps([status, started_at.isoformat(), source_statuses], sort_keys=True).encode()
    ).hexdigest()
    run = PipelineRun(
        pipeline_id=pipeline.id,
        is_simulated=True,
        external_run_key=f"sim-{uuid.uuid4().hex[:12]}",
        started_at=started_at,
        ended_at=None if open_run else started_at + timedelta(seconds=duration_seconds),
        duration_ms=None if open_run else duration_seconds * 1000,
        raw_status=raw_status or status,
        normalized_status=status,
        rows_processed=None if open_run else (240 if status == "succeeded" else 0),
        error_summary=error_summary,
        source_payload={"simulated": True},
        content_hash=digest,
        synced_at=started_at,
    )
    session.add(run)
    session.flush()
    ids = {
        s.key: s.id
        for s in session.scalars(select(Source).where(Source.pipeline_id == pipeline.id))
    }
    for key, source_status in source_statuses.items():
        session.add(
            PipelineRunSourceResult(
                pipeline_run_id=run.id,
                source_id=ids[key],
                status=source_status,
                content_hash=digest,
            )
        )
    session.flush()
    return run


def add_simulation_run(session: Session, **values) -> SimulationRun:
    row = SimulationRun(pipeline_is_simulated=True, **values)
    session.add(row)
    session.flush()
    return row


def get_simulation_run(session: Session, run_id: uuid.UUID) -> SimulationRun | None:
    return session.scalar(
        select(SimulationRun)
        .where(SimulationRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def count_active(session: Session) -> int:
    return session.scalar(
        select(func.count()).select_from(SimulationRun).where(SimulationRun.status == "completed")
    )


def list_simulation_runs(session: Session, limit: int = 50) -> list[tuple[SimulationRun, str]]:
    stmt = (
        select(SimulationRun, Pipeline.slug)
        .join(Pipeline, Pipeline.id == SimulationRun.pipeline_id)
        .order_by(SimulationRun.started_at.desc(), SimulationRun.id)
        .limit(limit)
    )
    return [(r, slug) for r, slug in session.execute(stmt).all()]


def open_incident_ids(session: Session, pipeline_id: uuid.UUID) -> list[uuid.UUID]:
    from dataops_ai.data_plane.models import TERMINAL_STATES, Incident

    return list(
        session.scalars(
            select(Incident.id).where(
                Incident.pipeline_id == pipeline_id,
                Incident.is_simulated.is_(True),
                Incident.lifecycle_state.notin_(TERMINAL_STATES),
            )
        )
    )


def incident_of_type(session: Session, pipeline_id: uuid.UUID, type_: str) -> uuid.UUID | None:
    from dataops_ai.data_plane.models import Incident

    return session.scalar(
        select(Incident.id).where(Incident.pipeline_id == pipeline_id, Incident.type == type_)
    )
