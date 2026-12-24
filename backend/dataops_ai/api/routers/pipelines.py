"""Read-only pipeline, run, source and freshness endpoints (viewer+)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from dataops_ai.api.auth.security import get_db, require_role
from dataops_ai.api.errors import AppError
from dataops_ai.api.routers.common import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    decode_cursor,
    encode_cursor,
    get_now,
    resolve_pipeline,
)
from dataops_ai.api.routers.freshness_rules import compute_health, sanitize_poll_error
from dataops_ai.api.schemas.observability import (
    ConnectorHealthOut,
    FreshnessOut,
    Page,
    PipelineOut,
    RunDetailOut,
    RunOut,
    RunSourceOut,
    SourceOut,
)
from dataops_ai.data_plane.models import Pipeline, PipelineRun
from dataops_ai.data_plane.repository import registry as registry_repo
from dataops_ai.data_plane.repository import runs as runs_repo

router = APIRouter(
    prefix="/pipelines", tags=["pipelines"], dependencies=[Depends(require_role("viewer"))]
)

NORMALIZED = ("running", "succeeded", "partial", "failed", "stuck", "unknown")


@router.get("", response_model=Page[PipelineOut])
def list_pipelines(
    session: Session = Depends(get_db), include_simulated: bool = False
) -> Page[PipelineOut]:
    rows = registry_repo.list_pipelines(session, include_simulated=include_simulated)
    return Page[PipelineOut](items=[PipelineOut.model_validate(p) for p in rows], next_cursor=None)


@router.get("/{pipeline_id}", response_model=PipelineOut)
def get_pipeline(pipeline: Pipeline = Depends(resolve_pipeline)) -> PipelineOut:
    return PipelineOut.model_validate(pipeline)


@router.get("/{pipeline_id}/sources", response_model=Page[SourceOut])
def list_sources(
    pipeline: Pipeline = Depends(resolve_pipeline), session: Session = Depends(get_db)
) -> Page[SourceOut]:
    rows = registry_repo.list_sources(session, pipeline.id)
    return Page[SourceOut](
        items=[
            SourceOut(id=s.id, key=s.key, display_name=s.display_name, is_optional=s.is_optional)
            for s in rows
        ],
        next_cursor=None,
    )


@router.get("/{pipeline_id}/runs", response_model=Page[RunOut])
def list_runs(
    pipeline: Pipeline = Depends(resolve_pipeline),
    session: Session = Depends(get_db),
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    status: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> Page[RunOut]:
    if status is not None and status not in NORMALIZED:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Request validation failed.",
            {"errors": [{"loc": ["query", "status"], "msg": f"must be one of {NORMALIZED}"}]},
        )
    after = decode_cursor(cursor) if cursor else None
    rows: list[PipelineRun] = runs_repo.list_runs(
        session, pipeline.id, limit=limit + 1, status=status, since=since, until=until, after=after
    )
    page, more = rows[:limit], len(rows) > limit
    next_cursor = encode_cursor(page[-1].started_at, page[-1].id) if more and page else None
    return Page[RunOut](items=[RunOut.model_validate(r) for r in page], next_cursor=next_cursor)


def _get_run(session: Session, pipeline: Pipeline, run_id: uuid.UUID) -> PipelineRun:
    run = runs_repo.get_run(session, pipeline.id, run_id)
    if run is None:
        raise AppError(404, "NOT_FOUND", "Run not found.")
    return run


@router.get("/{pipeline_id}/runs/{run_id}", response_model=RunDetailOut)
def get_run(
    run_id: uuid.UUID,
    pipeline: Pipeline = Depends(resolve_pipeline),
    session: Session = Depends(get_db),
) -> RunDetailOut:
    return RunDetailOut.model_validate(_get_run(session, pipeline, run_id))


@router.get("/{pipeline_id}/runs/{run_id}/sources", response_model=Page[RunSourceOut])
def list_run_sources(
    run_id: uuid.UUID,
    pipeline: Pipeline = Depends(resolve_pipeline),
    session: Session = Depends(get_db),
) -> Page[RunSourceOut]:
    run = _get_run(session, pipeline, run_id)
    return Page[RunSourceOut](
        items=[
            RunSourceOut(
                source=src.key,
                status=res.status,
                api_calls=res.api_calls,
                rows_written=res.rows_written,
                error_message=res.error_message,
            )
            for res, src in runs_repo.list_run_sources(session, run.id)
        ],
        next_cursor=None,
    )


@router.get("/{pipeline_id}/freshness", response_model=FreshnessOut)
def get_freshness(
    pipeline: Pipeline = Depends(resolve_pipeline),
    session: Session = Depends(get_db),
    now: datetime = Depends(get_now),
) -> FreshnessOut:
    state = runs_repo.get_sync_state(session, pipeline.id)
    latest = runs_repo.latest_run(session, pipeline.id)
    c_status = state.connector_health if state else "ok"
    failures = state.consecutive_poll_failures if state else 0
    last_ok = state.last_successful_poll_at if state else None
    health = compute_health(
        connector_status=c_status,
        consecutive_poll_failures=failures,
        last_successful_poll_at=last_ok,
        latest_run_status=latest.normalized_status if latest else None,
        last_known_run_at=latest.started_at if latest else None,
        freshness_threshold_seconds=pipeline.freshness_threshold_seconds,
        connector_unavailable_threshold=pipeline.connector_unavailable_threshold,
        now=now,
    )
    return FreshnessOut(
        pipeline_id=pipeline.id,
        slug=pipeline.slug,
        observed_health=health.observed_health,  # type: ignore[arg-type]
        is_breached=health.is_breached,
        connector_health=ConnectorHealthOut(
            status=c_status,  # type: ignore[arg-type]
            consecutive_poll_failures=failures,
            last_successful_poll_at=last_ok,
            last_poll_error=sanitize_poll_error(state.last_poll_error if state else None),
        ),
        last_known_run_at=latest.started_at if latest else None,
        freshness_threshold_seconds=pipeline.freshness_threshold_seconds,
    )
