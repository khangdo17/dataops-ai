"""Failure Simulation Lab endpoints (authenticated; synthetic ``sim_`` pipelines only)."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from dataops_ai.api.auth.security import Operator, get_db, require_role
from dataops_ai.api.errors import AppError
from dataops_ai.api.routers.common import get_now
from dataops_ai.api.routers.recovery import commit
from dataops_ai.api.schemas.recovery import (
    ScenarioCatalogueOut,
    ScenarioOut,
    SimulationRunOut,
    SimulationStartIn,
    TemplateOut,
)
from dataops_ai.control_plane.simulation import service
from dataops_ai.control_plane.simulation.scenarios import SCENARIOS, TEMPLATES
from dataops_ai.data_plane.repository import registry as registry_repo
from dataops_ai.data_plane.repository import simulation as repo

router = APIRouter(prefix="/simulation", tags=["simulation"])


def _out(session: Session, row, slug: str | None = None) -> SimulationRunOut:
    slug = slug or registry_repo.get_pipeline_by_id_or_slug(session, row.pipeline_id).slug
    data = {n: getattr(row, n) for n in SimulationRunOut.model_fields if n != "pipeline_slug"}
    return SimulationRunOut(pipeline_slug=slug, **data)


@router.get("/scenarios", response_model=ScenarioCatalogueOut)
def scenarios(_: Operator = Depends(require_role("viewer"))) -> ScenarioCatalogueOut:
    return ScenarioCatalogueOut(
        scenarios=[ScenarioOut(**vars(s)) for s in SCENARIOS.values()],
        pipeline_templates=[
            TemplateOut(key=k, display_name=t.display_name) for k, t in TEMPLATES.items()
        ],
    )


@router.get("/runs", response_model=list[SimulationRunOut])
def list_runs(
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
) -> list[SimulationRunOut]:
    return [_out(session, r, slug) for r, slug in repo.list_simulation_runs(session)]


@router.post("/runs", response_model=SimulationRunOut, status_code=201)
def start(
    body: SimulationStartIn,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> SimulationRunOut:
    row = commit(
        session,
        lambda: service.start(
            session,
            operator.id,
            now,
            scenario_key=body.scenario_key,
            template_key=body.pipeline_template,
        ),
    )
    return _out(session, row)


@router.delete("/runs/{run_id}", response_model=SimulationRunOut)
def cleanup(
    run_id: uuid.UUID,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> SimulationRunOut:
    try:
        row = commit(session, lambda: service.cleanup(session, run_id, operator.id, now))
    except service.SimulationNotFound:
        raise AppError(404, "NOT_FOUND", "Simulation run not found.") from None
    return _out(session, row)
