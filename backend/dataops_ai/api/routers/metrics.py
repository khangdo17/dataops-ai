"""Cross-pipeline overview (viewer+). Includes open incident counts (Phase 3)."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from dataops_ai.api.auth.security import get_db, require_role
from dataops_ai.api.routers.common import get_now
from dataops_ai.api.routers.freshness_rules import compute_health
from dataops_ai.api.schemas.observability import OverviewItem, OverviewOut
from dataops_ai.data_plane.repository import incidents as incidents_repo
from dataops_ai.data_plane.repository import runs as runs_repo

router = APIRouter(
    prefix="/metrics", tags=["metrics"], dependencies=[Depends(require_role("viewer"))]
)


@router.get("/overview", response_model=OverviewOut)
def overview(session: Session = Depends(get_db), now: datetime = Depends(get_now)) -> OverviewOut:
    items: list[OverviewItem] = []
    open_counts = incidents_repo.open_incident_counts(session)
    for pipeline, state in runs_repo.pipelines_with_state(session):
        latest = runs_repo.latest_run(session, pipeline.id)
        health = compute_health(
            connector_status=state.connector_health if state else "ok",
            consecutive_poll_failures=state.consecutive_poll_failures if state else 0,
            last_successful_poll_at=state.last_successful_poll_at if state else None,
            latest_run_status=latest.normalized_status if latest else None,
            last_known_run_at=latest.started_at if latest else None,
            freshness_threshold_seconds=pipeline.freshness_threshold_seconds,
            connector_unavailable_threshold=pipeline.connector_unavailable_threshold,
            now=now,
        )
        items.append(
            OverviewItem(
                pipeline_id=pipeline.id,
                slug=pipeline.slug,
                display_name=pipeline.display_name,
                latest_run_status=latest.normalized_status if latest else None,
                observed_health=health.observed_health,  # type: ignore[arg-type]
                is_breached=health.is_breached,
                last_synced_at=state.last_successful_poll_at if state else None,
                open_incident_count=open_counts.get(pipeline.id, 0),
            )
        )
    return OverviewOut(items=items)
