"""Response models for the Phase 2 read-only API (docs/PHASE2_CONTRACT.md section 7).

Deliberately contains no field for credential references or any secret-shaped value.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

ObservedHealth = Literal["healthy", "failed", "unknown"]


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None = None


class PipelineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    display_name: str
    declared_schedule: str
    declared_schedule_interval_seconds: int
    job_timeout_seconds: int
    has_run_id_correlator: bool
    freshness_threshold_seconds: int
    partial_streak_threshold: int
    connector_unavailable_threshold: int
    is_simulated: bool


class SourceOut(BaseModel):
    id: uuid.UUID
    key: str
    display_name: str
    is_optional: bool


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    pipeline_id: uuid.UUID
    external_run_key: str
    started_at: datetime
    ended_at: datetime | None
    duration_ms: int | None
    raw_status: str
    normalized_status: str
    rows_processed: int | None
    rows_failed: int | None
    error_summary: str | None


class RunDetailOut(RunOut):
    raw_error_detail: Any | None
    source_payload: Any


class RunSourceOut(BaseModel):
    source: str
    status: str
    api_calls: int | None
    rows_written: int | None
    error_message: str | None


class ConnectorHealthOut(BaseModel):
    status: Literal["ok", "error"]
    consecutive_poll_failures: int
    last_successful_poll_at: datetime | None
    last_poll_error: str | None


class FreshnessOut(BaseModel):
    pipeline_id: uuid.UUID
    slug: str
    observed_health: ObservedHealth
    is_breached: bool | None
    connector_health: ConnectorHealthOut
    last_known_run_at: datetime | None
    freshness_threshold_seconds: int


class OverviewItem(BaseModel):
    pipeline_id: uuid.UUID
    slug: str
    display_name: str
    latest_run_status: str | None
    observed_health: ObservedHealth
    is_breached: bool | None
    last_synced_at: datetime | None
    open_incident_count: int = 0


class OverviewOut(BaseModel):
    items: list[OverviewItem]
