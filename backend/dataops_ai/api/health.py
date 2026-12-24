"""Unauthenticated liveness / readiness. Bodies never carry secrets or exception text."""

from __future__ import annotations

import logging
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from dataops_ai.data_plane.migration_runner import head_revision

logger = logging.getLogger("dataops_ai.api")
router = APIRouter(tags=["health"])


# async: answered on the event loop, so busy worker threads never delay the health check.
@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
def readyz(request: Request) -> JSONResponse:
    # In prod an anonymous call must not reach the database: it would wake it and burn quota.
    settings = request.app.state.settings
    token = settings.readiness_token
    if token or settings.app_env == "prod":
        sent = request.headers.get("X-Readiness-Token", "")
        if not token or not secrets.compare_digest(sent.encode(), token.encode()):
            return JSONResponse({"status": "forbidden"}, status_code=403)
    checks = {"database": "fail", "migrations": "fail"}
    try:
        with request.app.state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            checks["database"] = "ok"
            current = conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            if current == [head_revision()]:
                checks["migrations"] = "ok"
    except Exception:
        logger.warning("readiness check failed")
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        {"status": "ready" if ok else "not_ready", "checks": checks},
        status_code=200 if ok else 503,
    )
