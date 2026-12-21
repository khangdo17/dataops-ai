"""Shared helpers for read routers: cursors, id resolution, clock."""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from datetime import UTC, datetime

from fastapi import Depends
from sqlalchemy.orm import Session

from dataops_ai.api.auth.security import get_db
from dataops_ai.api.errors import AppError
from dataops_ai.data_plane.models import Pipeline
from dataops_ai.data_plane.repository import registry as registry_repo

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def get_now() -> datetime:
    """Overridable clock (``app.dependency_overrides``) for deterministic tests."""
    return datetime.now(UTC)


def encode_cursor(started_at: datetime, row_id: uuid.UUID) -> str:
    raw = json.dumps({"s": started_at.isoformat(), "i": str(row_id)}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
        started = datetime.fromisoformat(data["s"])
        if started.tzinfo is None:
            raise ValueError("naive")
        return started, uuid.UUID(data["i"])
    except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise AppError(
            422, "VALIDATION_ERROR", "Invalid cursor.", {"errors": [{"loc": ["query", "cursor"]}]}
        ) from None


def resolve_pipeline(pipeline_id: str, session: Session = Depends(get_db)) -> Pipeline:
    """Path id is a UUID or a slug."""
    pipeline = registry_repo.get_pipeline_by_id_or_slug(session, pipeline_id)
    if pipeline is None:
        raise AppError(404, "NOT_FOUND", "Pipeline not found.")
    return pipeline
