"""Response/request models for the Phase 3 incident API (docs/PHASE3_CONTRACT.md section 6).

``dedup_key`` is deliberately absent: it is an internal idempotency detail.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

IncidentType = Literal[
    "run_failed",
    "run_stuck",
    "run_partial_streak",
    "freshness_sla_breach",
    "schema_drift",
    "connector_unavailable",
]
Severity = Literal["info", "warning", "critical"]
IncidentStatus = Literal["open", "acknowledged", "resolved"]
LifecycleState = Literal[
    "detected",
    "investigating",
    "root_cause_identified",
    "recovery_proposed",
    "recovery_approved",
    "recovery_executing",
    "recovery_validated",
    "recovery_failed",
    "resolved",
    "reopened",
    "closed_no_action",
]
ResolutionMethod = Literal["system_detected_recovery", "manual_override", "automated_revalidation"]
Action = Literal["comment", "acknowledge", "unacknowledge", "resolve", "close_no_action", "reopen"]


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    pipeline_id: uuid.UUID
    pipeline_slug: str | None = None
    is_simulated: bool = False
    type: str
    severity: str
    status: str
    lifecycle_state: str
    triggering_pipeline_run_id: uuid.UUID | None = None
    summary: str
    evidence: Any | None = None
    detected_at: datetime
    resolved_at: datetime | None = None
    acknowledged_by_id: uuid.UUID | None = None
    acknowledged_at: datetime | None = None
    condition_cleared_at: datetime | None = None
    allowed_actions: list[str] = Field(default_factory=list)


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor: str
    event_type: str
    from_state: str | None = None
    to_state: str | None = None
    detail: Any | None = None
    occurred_at: datetime


class CommentIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class ReasonIn(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


class ResolveIn(BaseModel):
    resolution_method: ResolutionMethod
    resolution_reason: str | None = Field(default=None, max_length=1000)
