"""Three-way observed-health rules (docs/PHASE2_CONTRACT.md section 7; SYSTEM_DESIGN.md 13).

Pure functions: no I/O, no clock. ``connector error`` is never a pipeline signal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

LAST_POLL_ERROR_MAX_CHARS = 200

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
# JWT-shaped or long opaque token-shaped strings are never echoed (defence in depth:
# the collector already sanitizes before storage).
_SECRET_SHAPED = re.compile(r"eyJ[A-Za-z0-9_\-]{8,}(?:\.[A-Za-z0-9_\-]+)*|[A-Za-z0-9_\-]{32,}")


def sanitize_poll_error(raw: str | None) -> str | None:
    if raw is None:
        return None
    text = _SECRET_SHAPED.sub("[redacted]", _CONTROL.sub(" ", raw)).strip()
    if len(text) > LAST_POLL_ERROR_MAX_CHARS:
        text = text[: LAST_POLL_ERROR_MAX_CHARS - 1] + "…"
    return text or None


@dataclass(frozen=True)
class Health:
    observed_health: str  # healthy | failed | unknown
    is_breached: bool | None


def compute_health(
    *,
    connector_status: str,
    consecutive_poll_failures: int,
    last_successful_poll_at: datetime | None,
    latest_run_status: str | None,
    last_known_run_at: datetime | None,
    freshness_threshold_seconds: int,
    connector_unavailable_threshold: int,
    now: datetime,
) -> Health:
    # 1. We cannot see the pipeline: unknown, and never breached.
    if connector_status == "error" and consecutive_poll_failures >= connector_unavailable_threshold:
        return Health("unknown", None)
    if last_successful_poll_at is None:
        return Health("unknown", None)
    # 2. Poll succeeded but nothing was ever collected: staleness has no reference point.
    #    Reported as unknown rather than fabricating "healthy" (flagged to the lead).
    if latest_run_status is None or last_known_run_at is None:
        return Health("unknown", None)
    # 3. A well-formed failed/stuck run, or no new run within the threshold, is a pipeline signal.
    stale = (now - last_known_run_at).total_seconds() > freshness_threshold_seconds
    if latest_run_status in ("failed", "stuck") or stale:
        return Health("failed", True)
    return Health("healthy", False)
