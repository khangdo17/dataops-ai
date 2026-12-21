"""Normalizer: raw upstream run row -> canonical run + derived per-source results.

Pure functions (no DB, no network, no clock except the injected ``now``). Status mapping per
DATA_MODEL 6.7: anything unrecognized maps to ``unknown``, never ``failed`` or ``succeeded``.
content_hash per 6.5 covers the run's own mutable fields AND its per-source children.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from dataops_ai.data_plane.sanitize import sanitize_json, sanitize_text

AIR_QUALITY_TABLE = "air_quality_pipeline_runs"
MARKET_PULSE_TABLE = "pipeline_runs"

_AQ_STATUS = {
    "running": "running",
    "success": "succeeded",
    "partial_success": "partial",
    "failed": "failed",
}
_MP_STATUS = {"success": "succeeded", "partial": "partial", "failed": "failed"}
# Per-source statuses (child rows). "skipped" covers upstream disabled/unconfigured/skipped.
_AQ_SOURCE_STATUS = {
    "success": "succeeded",
    "partial_success": "partial",
    "failed": "failed",
    "disabled": "skipped",
    "unconfigured": "skipped",
    "skipped": "skipped",
    "scheduled": "skipped",
    "running": "running",
}


class UnsupportedTableError(ValueError):
    pass


@dataclass(frozen=True)
class NormalizedSourceResult:
    source_key: str
    status: str
    api_calls: int | None
    rows_written: int | None
    error_message: str | None
    content_hash: str


@dataclass(frozen=True)
class NormalizedRun:
    external_run_key: str
    external_id: int | None
    started_at: datetime
    ended_at: datetime | None
    duration_ms: int | None
    raw_status: str
    normalized_status: str
    rows_processed: int | None
    rows_failed: int | None
    error_summary: str | None
    raw_error_detail: Any | None
    source_payload: dict[str, Any]
    content_hash: str
    sources: tuple[NormalizedSourceResult, ...] = field(default_factory=tuple)
    unrecognized_status: bool = False


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=True)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt else None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _source_hash(status: str, api_calls: int | None, rows_written: int | None, err: str | None):
    return _sha(
        canonical_json(
            {
                "status": status,
                "api_calls": api_calls,
                "rows_written": rows_written,
                "error_message": err,
            }
        )
    )


def _source(key: str, status: str, api_calls=None, rows_written=None, err=None):
    return NormalizedSourceResult(
        key,
        status,
        api_calls,
        rows_written,
        err,
        _source_hash(status, api_calls, rows_written, err),
    )


def compute_content_hash(
    *,
    raw_status: str,
    ended_at: datetime | None,
    duration_ms: int | None,
    rows_processed: int | None,
    rows_failed: int | None,
    error_summary: str | None,
    raw_error_detail: Any,
    sources: tuple[NormalizedSourceResult, ...],
) -> str:
    own = _sha(
        canonical_json(
            {
                "raw_status": raw_status,
                "ended_at": _iso(ended_at),
                "duration_ms": duration_ms,
                "rows_processed": rows_processed,
                "rows_failed": rows_failed,
                "error_summary": error_summary,
                "raw_error_detail": raw_error_detail,
            }
        )
    )
    children = "".join(s.content_hash for s in sorted(sources, key=lambda s: s.source_key))
    return _sha(own + _sha(children))


def _error_detail(raw_text: Any) -> Any | None:
    if raw_text in (None, ""):
        return None
    if isinstance(raw_text, str):
        try:
            parsed = json.loads(raw_text)
        except ValueError:
            return {"message": sanitize_text(raw_text)}
        if isinstance(parsed, (list, dict)):
            return sanitize_json(parsed)
        return {"message": sanitize_text(raw_text)}
    if isinstance(raw_text, (list, dict)):
        return sanitize_json(raw_text)
    return {"message": sanitize_text(raw_text)}


def _maybe_stuck(status: str, started_at: datetime, ended_at, timeout_s: int, now: datetime):
    if status == "running" and ended_at is None and now - started_at > timedelta(seconds=timeout_s):
        return "stuck"
    return status


def _normalize_air_quality(raw: dict[str, Any], timeout_s: int, now: datetime) -> NormalizedRun:
    run_id = raw.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("air_quality row has no run_id")
    started = _ts(raw.get("started_at"))
    if started is None:
        raise ValueError("air_quality row has no parseable started_at")
    ended = _ts(raw.get("ended_at"))
    raw_status = str(raw.get("status"))
    mapped = _AQ_STATUS.get(raw_status)
    unrecognized = mapped is None
    status = _maybe_stuck(mapped or "unknown", started, ended, timeout_s, now)
    duration = int((ended - started).total_seconds() * 1000) if ended else None
    run_running = status in ("running", "stuck")
    sources = []
    for key, s_col, c_col in (
        ("google_aq", "google_status", "google_api_calls"),
        ("open_meteo_cams", "open_meteo_status", "open_meteo_api_calls"),
    ):
        raw_s = raw.get(s_col)
        if raw_s is None:
            s_status = "running" if run_running else "unknown"
        else:
            s_status = _AQ_SOURCE_STATUS.get(str(raw_s), "unknown")
        sources.append(_source(key, s_status, api_calls=_int(raw.get(c_col))))
    summary = sanitize_text(raw.get("error_message"))
    detail = _error_detail(raw.get("error_message"))
    rows_processed, rows_failed = _int(raw.get("rows_processed")), _int(raw.get("rows_failed"))
    srcs = tuple(sources)
    return NormalizedRun(
        external_run_key=run_id,
        external_id=_int(raw.get("id")),
        started_at=started,
        ended_at=ended,
        duration_ms=duration,
        raw_status=raw_status,
        normalized_status=status,
        rows_processed=rows_processed,
        rows_failed=rows_failed,
        error_summary=summary,
        raw_error_detail=detail,
        source_payload=raw,
        content_hash=compute_content_hash(
            raw_status=raw_status,
            ended_at=ended,
            duration_ms=duration,
            rows_processed=rows_processed,
            rows_failed=rows_failed,
            error_summary=summary,
            raw_error_detail=detail,
            sources=srcs,
        ),
        sources=srcs,
        unrecognized_status=unrecognized,
    )


def _normalize_market_pulse(raw: dict[str, Any], timeout_s: int, now: datetime) -> NormalizedRun:
    rid = _int(raw.get("id"))
    if rid is None:
        raise ValueError("market_pulse row has no integer id")
    started = _ts(raw.get("run_at"))
    if started is None:
        raise ValueError("market_pulse row has no parseable run_at")
    raw_status = str(raw.get("status"))
    mapped = _MP_STATUS.get(raw_status)
    status = mapped or "unknown"
    src_map = raw.get("sources")
    sources = []
    for key in ("crypto", "exchange", "vnindex"):
        v = src_map.get(key) if isinstance(src_map, dict) else None
        s_status = "unknown" if not isinstance(v, bool) else ("succeeded" if v else "failed")
        sources.append(_source(key, s_status))
    summary = sanitize_text(raw.get("error_msg"))
    detail = {"message": summary} if summary else None
    duration = _int(raw.get("duration_ms"))
    rows_processed = _int(raw.get("rows_written"))
    srcs = tuple(sources)
    # Upstream captures run_at at run START and inserts the row only after the run finished
    # (vietnam-market-pulse pipeline/run.py), so row existence means "finished" and the end time
    # is run_at + duration_ms. Derived, not observed; None when duration is unknown.
    ended = started + timedelta(milliseconds=duration) if duration is not None else None
    return NormalizedRun(
        external_run_key=str(rid),
        external_id=rid,
        started_at=started,
        ended_at=ended,
        duration_ms=duration,
        raw_status=raw_status,
        normalized_status=status,
        rows_processed=rows_processed,
        rows_failed=None,
        error_summary=summary,
        raw_error_detail=detail,
        source_payload=raw,
        content_hash=compute_content_hash(
            raw_status=raw_status,
            ended_at=ended,
            duration_ms=duration,
            rows_processed=rows_processed,
            rows_failed=None,
            error_summary=summary,
            raw_error_detail=detail,
            sources=srcs,
        ),
        sources=srcs,
        unrecognized_status=mapped is None,
    )


def normalize_run(
    run_metadata_table: str, raw: dict[str, Any], *, job_timeout_seconds: int, now: datetime
) -> NormalizedRun:
    """Raises ValueError for a structurally unusable row (caller counts it as rejected)."""
    if run_metadata_table == AIR_QUALITY_TABLE:
        return _normalize_air_quality(raw, job_timeout_seconds, now)
    if run_metadata_table == MARKET_PULSE_TABLE:
        return _normalize_market_pulse(raw, job_timeout_seconds, now)
    raise UnsupportedTableError(f"unsupported run_metadata_table: {run_metadata_table!r}")
