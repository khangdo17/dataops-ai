"""Investigation endpoints (docs/PHASE4_CONTRACT.md section 9).

The intelligence plane never changes incident state and neither does this router: it only calls
the plane's public service functions. ``create_investigation`` flushes; this router commits and
then wakes the runtime (when one is running). AI text is returned as plain strings.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from dataops_ai.api.auth.security import Operator, get_db, require_role
from dataops_ai.api.errors import AppError
from dataops_ai.api.routers.common import decode_cursor, encode_cursor, get_now
from dataops_ai.api.schemas.investigations import (
    IntelligenceStatusOut,
    InvestigationCreated,
    InvestigationOut,
    InvestigationRequest,
    UsageOut,
)
from dataops_ai.api.schemas.observability import Page
from dataops_ai.intelligence_plane.investigation import service

router = APIRouter(tags=["investigations"])

DEFAULT_LIMIT = 20
MAX_LIMIT = 100


def _out(session: Session, inv) -> InvestigationOut:
    totals = service.investigation_usage(session, inv.id)
    usage = UsageOut(
        input_tokens=totals.tokens_in,
        cached_input_tokens=totals.tokens_cached,
        output_tokens=totals.tokens_out,
        reasoning_tokens=totals.tokens_reasoning,
        cost_usd=float(totals.cost_usd),
    )
    return InvestigationOut(
        id=inv.id,
        incident_id=inv.incident_id,
        status=inv.status,
        outcome=inv.outcome,
        provider=inv.provider,
        model=inv.model,
        prompt_version=inv.prompt_version,
        schema_version=inv.schema_version,
        confidence_level=inv.confidence_level,
        result=inv.result,
        evidence=inv.evidence or [],
        retrieved=inv.retrieved or [],
        citation_validation=inv.citation_validation,
        error_code=inv.error_code,
        error_detail=inv.error_detail,
        usage=usage,
        latency_ms=inv.latency_ms,
        is_simulated=inv.is_simulated,
        created_at=inv.created_at,
        started_at=inv.started_at,
        completed_at=inv.completed_at,
    )


@router.get("/intelligence/status", response_model=IntelligenceStatusOut)
def intelligence_status(
    request: Request,
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
    now: datetime = Depends(get_now),
) -> IntelligenceStatusOut:
    status = service.intelligence_status(session, request.app.state.settings, now)
    return IntelligenceStatusOut(**status.as_dict())


@router.post(
    "/incidents/{incident_id}/investigations",
    response_model=InvestigationCreated,
    status_code=200,
)
def create_investigation(
    incident_id: uuid.UUID,
    request: Request,
    response: Response,
    body: InvestigationRequest | None = None,
    session: Session = Depends(get_db),
    operator: Operator = Depends(require_role("operator")),
    now: datetime = Depends(get_now),
) -> InvestigationCreated:
    runtime = getattr(request.app.state, "intel_runtime", None)
    try:
        if runtime is not None:
            runtime.reconcile(now)  # orphaned leases -> failed, before deciding what is "active"
        result = service.create_investigation(
            session,
            incident_id,
            operator.id,
            now,
            body.model if body else None,
            settings=request.app.state.settings,
        )
        session.commit()
    except service.IntelligenceDisabled:
        session.rollback()
        raise AppError(
            503, "INTELLIGENCE_DISABLED", "AI investigation is disabled on this deployment."
        ) from None
    except service.IncidentNotFound:
        session.rollback()
        raise AppError(404, "INCIDENT_NOT_FOUND", "Incident not found.") from None
    except service.InvestigationNotAllowed as e:
        session.rollback()
        raise AppError(
            409,
            "INVESTIGATION_NOT_ALLOWED",
            "An investigation cannot run right now.",
            {"reasons": list(e.reasons)},
        ) from None
    except BaseException:
        session.rollback()
        raise
    if result.created:
        response.status_code = 202
        if runtime is not None:
            runtime.notify()
    return InvestigationCreated(
        investigation=_out(session, result.investigation),
        created=result.created,
        cached=result.cached,
    )


@router.get("/incidents/{incident_id}/investigations", response_model=Page[InvestigationOut])
def list_investigations(
    incident_id: uuid.UUID,
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> Page[InvestigationOut]:
    from dataops_ai.data_plane.repository import incidents as incidents_repo

    if incidents_repo.get_incident(session, incident_id) is None:
        raise AppError(404, "INCIDENT_NOT_FOUND", "Incident not found.")
    after = decode_cursor(cursor) if cursor else None
    rows = service.list_investigations(session, incident_id, cursor=after, limit=limit + 1)
    page, more = rows[:limit], len(rows) > limit
    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if more and page else None
    return Page[InvestigationOut](items=[_out(session, r) for r in page], next_cursor=next_cursor)


@router.get("/investigations/{investigation_id}", response_model=InvestigationOut)
def get_investigation(
    investigation_id: uuid.UUID,
    session: Session = Depends(get_db),
    _: Operator = Depends(require_role("viewer")),
) -> InvestigationOut:
    inv = service.get_investigation(session, investigation_id)
    if inv is None:
        raise AppError(404, "INVESTIGATION_NOT_FOUND", "Investigation not found.")
    return _out(session, inv)
