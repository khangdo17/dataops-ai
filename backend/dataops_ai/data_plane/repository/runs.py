"""Run / sync-state persistence: guarded upserts, checkpoints, locks, read queries.

The sole issuer of SQL for pipeline_run, pipeline_run_source_result and sync_state. Semantics
follow docs/DATA_MODEL.md 6.1-6.4: stale-update guard on every upsert, cursor advanced in the
same transaction as the data, keyset pagination, per-pipeline advisory lock. At-least-once +
idempotent/monotonic application; no exactly-once claim.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, func, literal_column, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import (
    Pipeline,
    PipelineRun,
    PipelineRunSourceResult,
    Source,
    SyncState,
)
from dataops_ai.data_plane.normalize import NormalizedRun

_LOCK_NAMESPACE = "dataops_ai.collector"


# -- advisory lock (6.4) -------------------------------------------------------------------
def try_collector_lock(conn: Connection, pipeline_id: uuid.UUID) -> bool:
    got = conn.execute(
        text("select pg_try_advisory_lock(hashtext(:ns), hashtext(:p))"),
        {"ns": _LOCK_NAMESPACE, "p": str(pipeline_id)},
    ).scalar_one()
    conn.commit()
    return bool(got)


def release_collector_lock(conn: Connection, pipeline_id: uuid.UUID) -> None:
    conn.execute(
        text("select pg_advisory_unlock(hashtext(:ns), hashtext(:p))"),
        {"ns": _LOCK_NAMESPACE, "p": str(pipeline_id)},
    )
    conn.commit()


# -- sync_state ----------------------------------------------------------------------------
def get_sync_state(session: Session, pipeline_id: uuid.UUID) -> SyncState | None:
    return session.get(SyncState, pipeline_id)


def reserve_cycle_seq(session: Session, pipeline_id: uuid.UUID, lock_until: datetime) -> int:
    """6.1: read-and-increment next_cycle_seq (caller commits BEFORE the upstream call)."""
    seq = session.scalar(
        update(SyncState)
        .where(SyncState.pipeline_id == pipeline_id)
        .values(next_cycle_seq=SyncState.next_cycle_seq + 1, collector_lock_held_until=lock_until)
        .returning(SyncState.next_cycle_seq - 1)
    )
    if seq is None:
        raise LookupError("no sync_state row for pipeline")
    return int(seq)


def advance_cursor(session: Session, pipeline_id: uuid.UUID, max_external_id: int) -> None:
    """Monotonic: never moves the cursor backwards."""
    session.execute(
        update(SyncState)
        .where(SyncState.pipeline_id == pipeline_id)
        .values(
            last_seen_external_id=func.greatest(
                func.coalesce(SyncState.last_seen_external_id, max_external_id), max_external_id
            )
        )
    )


def record_poll_success(
    session: Session, pipeline_id: uuid.UUID, now: datetime, *, watch_list: list[str] | None = None
) -> None:
    values: dict[str, Any] = {
        "last_poll_at": now,
        "last_poll_status": "ok",
        "last_poll_error": None,
        "connector_health": "ok",
        "consecutive_poll_failures": 0,
        "last_successful_poll_at": now,
        "collector_lock_held_until": None,
    }
    if watch_list is not None:
        values["open_run_watch_list"] = watch_list
    session.execute(update(SyncState).where(SyncState.pipeline_id == pipeline_id).values(**values))


def record_poll_failure(
    session: Session, pipeline_id: uuid.UUID, now: datetime, sanitized_error: str
) -> None:
    """Connector health only. Touches no pipeline_run row, never a pipeline status."""
    session.execute(
        update(SyncState)
        .where(SyncState.pipeline_id == pipeline_id)
        .values(
            last_poll_at=now,
            last_poll_status="error",
            last_poll_error=sanitized_error,
            connector_health="error",
            consecutive_poll_failures=SyncState.consecutive_poll_failures + 1,
            collector_lock_held_until=None,
        )
    )


def clear_lock_lease(session: Session, pipeline_id: uuid.UUID) -> None:
    session.execute(
        update(SyncState)
        .where(SyncState.pipeline_id == pipeline_id)
        .values(collector_lock_held_until=None)
    )


def record_reconciliation(session: Session, pipeline_id: uuid.UUID, now: datetime) -> None:
    session.execute(
        update(SyncState)
        .where(SyncState.pipeline_id == pipeline_id)
        .values(last_reconciliation_at=now)
    )


def set_watch_list(session: Session, pipeline_id: uuid.UUID, keys: list[str]) -> None:
    session.execute(
        update(SyncState)
        .where(SyncState.pipeline_id == pipeline_id)
        .values(open_run_watch_list=keys)
    )


# -- run reads used by the sync engine -----------------------------------------------------
def existing_runs(
    session: Session, pipeline_id: uuid.UUID, keys: Sequence[str]
) -> dict[str, tuple[str, str, int]]:
    """external_run_key -> (content_hash, normalized_status, last_applied_cycle_seq)."""
    if not keys:
        return {}
    rows = session.execute(
        select(
            PipelineRun.external_run_key,
            PipelineRun.content_hash,
            PipelineRun.normalized_status,
            PipelineRun.last_applied_cycle_seq,
        ).where(PipelineRun.pipeline_id == pipeline_id, PipelineRun.external_run_key.in_(keys))
    )
    return {k: (h, s, int(q)) for k, h, s, q in rows}


def open_run_keys(
    session: Session, pipeline_id: uuid.UUID, started_after: datetime, limit: int
) -> list[str]:
    """Watch list: runs still running/stuck, within the max watch age (partial index)."""
    return list(
        session.scalars(
            select(PipelineRun.external_run_key)
            .where(
                PipelineRun.pipeline_id == pipeline_id,
                PipelineRun.normalized_status.in_(("running", "stuck")),
                PipelineRun.started_at >= started_after,
            )
            .order_by(PipelineRun.started_at.desc())
            .limit(limit)
        )
    )


def source_ids_by_key(session: Session, pipeline_id: uuid.UUID) -> dict[str, uuid.UUID]:
    return {
        k: i
        for k, i in session.execute(
            select(Source.key, Source.id).where(Source.pipeline_id == pipeline_id)
        )
    }


# -- guarded upserts (6.1) -----------------------------------------------------------------
def upsert_run(
    session: Session,
    pipeline_id: uuid.UUID,
    run: NormalizedRun,
    seq: int,
    source_ids: dict[str, uuid.UUID],
    now: datetime,
) -> bool:
    """Guarded upsert of one run + its derived source results. True if applied, False if a
    newer cycle already wrote the row (stale response: correct no-op, children untouched)."""
    values = dict(
        pipeline_id=pipeline_id,
        is_simulated=False,
        external_run_key=run.external_run_key,
        external_id=run.external_id,
        started_at=run.started_at,
        ended_at=run.ended_at,
        duration_ms=run.duration_ms,
        raw_status=run.raw_status,
        normalized_status=run.normalized_status,
        rows_processed=run.rows_processed,
        rows_failed=run.rows_failed,
        error_summary=run.error_summary,
        raw_error_detail=run.raw_error_detail,
        source_payload=run.source_payload,
        content_hash=run.content_hash,
        last_applied_cycle_seq=seq,
        synced_at=now,
    )
    stmt = insert(PipelineRun).values(**values)
    excluded = stmt.excluded
    update_cols = {
        c: getattr(excluded, c)
        for c in (
            "external_id",
            "started_at",
            "ended_at",
            "duration_ms",
            "raw_status",
            "normalized_status",
            "rows_processed",
            "rows_failed",
            "error_summary",
            "raw_error_detail",
            "source_payload",
            "content_hash",
            "last_applied_cycle_seq",
        )
    }
    # synced_at only moves when content actually changed (identical replay = data no-op).
    update_cols["synced_at"] = literal_column(
        "CASE WHEN pipeline_run.content_hash IS DISTINCT FROM excluded.content_hash "
        "OR pipeline_run.normalized_status IS DISTINCT FROM excluded.normalized_status "
        "THEN excluded.synced_at ELSE pipeline_run.synced_at END"
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["pipeline_id", "external_run_key"],
        set_=update_cols,
        where=PipelineRun.last_applied_cycle_seq < excluded.last_applied_cycle_seq,
    ).returning(PipelineRun.id)
    run_id = session.scalar(stmt)
    if run_id is None:
        return False
    for child in run.sources:
        source_id = source_ids.get(child.source_key)
        if source_id is None:
            continue  # unregistered source key: parent still stored, child skipped
        cstmt = insert(PipelineRunSourceResult).values(
            pipeline_run_id=run_id,
            source_id=source_id,
            status=child.status,
            api_calls=child.api_calls,
            rows_written=child.rows_written,
            error_message=child.error_message,
            content_hash=child.content_hash,
        )
        session.execute(
            cstmt.on_conflict_do_update(
                index_elements=["pipeline_run_id", "source_id"],
                set_={
                    "status": cstmt.excluded.status,
                    "api_calls": cstmt.excluded.api_calls,
                    "rows_written": cstmt.excluded.rows_written,
                    "error_message": cstmt.excluded.error_message,
                    "content_hash": cstmt.excluded.content_hash,
                },
            )
        )
    return True


def touch_run_seq(session: Session, pipeline_id: uuid.UUID, key: str, seq: int) -> None:
    """Unchanged row seen by a newer cycle: bump the guard sequence only (data untouched)."""
    session.execute(
        update(PipelineRun)
        .where(
            PipelineRun.pipeline_id == pipeline_id,
            PipelineRun.external_run_key == key,
            PipelineRun.last_applied_cycle_seq < seq,
        )
        .values(last_applied_cycle_seq=seq)
    )


# -- read queries (API) --------------------------------------------------------------------
def list_runs(
    session: Session,
    pipeline_id: uuid.UUID,
    *,
    limit: int,
    status: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    after: tuple[datetime, uuid.UUID] | None = None,
) -> list[PipelineRun]:
    """Ordered started_at DESC, id DESC; keyset ``after`` = (started_at, id) of the last row."""
    stmt = select(PipelineRun).where(PipelineRun.pipeline_id == pipeline_id)
    if status:
        stmt = stmt.where(PipelineRun.normalized_status == status)
    if since:
        stmt = stmt.where(PipelineRun.started_at >= since)
    if until:
        stmt = stmt.where(PipelineRun.started_at <= until)
    if after:
        stmt = stmt.where(
            (PipelineRun.started_at < after[0])
            | ((PipelineRun.started_at == after[0]) & (PipelineRun.id < after[1]))
        )
    stmt = stmt.order_by(PipelineRun.started_at.desc(), PipelineRun.id.desc()).limit(limit)
    return list(session.scalars(stmt))


def get_run(session: Session, pipeline_id: uuid.UUID, run_id: uuid.UUID) -> PipelineRun | None:
    return session.scalar(
        select(PipelineRun).where(PipelineRun.pipeline_id == pipeline_id, PipelineRun.id == run_id)
    )


def latest_run(session: Session, pipeline_id: uuid.UUID) -> PipelineRun | None:
    return session.scalar(
        select(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline_id)
        .order_by(PipelineRun.started_at.desc(), PipelineRun.id.desc())
        .limit(1)
    )


def list_run_sources(
    session: Session, run_id: uuid.UUID
) -> list[tuple[PipelineRunSourceResult, Source]]:
    rows = session.execute(
        select(PipelineRunSourceResult, Source)
        .join(Source, Source.id == PipelineRunSourceResult.source_id)
        .where(PipelineRunSourceResult.pipeline_run_id == run_id)
        .order_by(Source.key)
    )
    return [(r, s) for r, s in rows]


def count_runs(session: Session, pipeline_id: uuid.UUID) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(PipelineRun)
            .where(PipelineRun.pipeline_id == pipeline_id)
        )
        or 0
    )


def pipelines_with_state(session: Session) -> list[tuple[Pipeline, SyncState | None]]:
    rows = session.execute(
        select(Pipeline, SyncState)
        .outerjoin(SyncState, SyncState.pipeline_id == Pipeline.id)
        .where(Pipeline.is_simulated.is_(False))
        .order_by(Pipeline.slug)
    )
    return [(p, s) for p, s in rows]
