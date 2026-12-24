"""Plain-data inputs to the pure rules (no ORM objects, no I/O)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class RunFact:
    id: uuid.UUID
    external_id: int | None
    started_at: datetime
    ended_at: datetime | None
    normalized_status: str
    raw_status: str
    manually_closed: bool = False


@dataclass(frozen=True)
class OpenIncidentFact:
    """A non-terminal incident whose condition has not yet been marked cleared."""

    id: uuid.UUID
    type: str
    dedup_key: str
    triggering_run_id: uuid.UUID | None
    evidence: dict[str, Any]


@dataclass(frozen=True)
class PipelineFacts:
    pipeline_id: uuid.UUID
    slug: str
    created_at: datetime
    freshness_threshold_seconds: int
    partial_streak_threshold: int
    connector_unavailable_threshold: int
    consecutive_poll_failures: int
    last_successful_poll_at: datetime | None
    # runs with started_at >= now - run_age_limit (any order; rules sort)
    candidate_runs: tuple[RunFact, ...] = ()
    # non-running runs newest-first in (started_at DESC, external_id DESC NULLS LAST, id) order:
    # the leading `partial` block plus the first non-partial run that ends it (if any).
    streak_prefix: tuple[RunFact, ...] = ()
    last_success: RunFact | None = None
    open_incidents: tuple[OpenIncidentFact, ...] = ()
    # current normalized_status of the runs that triggered open run_stuck incidents
    trigger_run_status: dict[uuid.UUID, str] = field(default_factory=dict)
