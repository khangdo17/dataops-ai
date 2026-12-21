"""Sync engine implementing docs/DATA_MODEL.md 6.1-6.8 for one pipeline at a time.

Guarantees (and non-guarantees): at-least-once polling + bounded reconciliation, applied with
idempotent, order-safe upserts (stale-update guard on a per-pipeline cycle sequence). The
checkpoint advances in the same transaction as the page it covers. No exactly-once claim.

A connector failure updates ``sync_state`` connector health only; it never touches pipeline_run
rows or any pipeline status (connector health != pipeline health).
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.data_plane.collectors.base import (
    Connector,
    ConnectorError,
    ConnectorTarget,
    Row,
)
from dataops_ai.data_plane.normalize import NormalizedRun, normalize_run
from dataops_ai.data_plane.repository import registry as reg
from dataops_ai.data_plane.repository import runs as repo
from dataops_ai.data_plane.sanitize import POLL_ERROR_MAX_LENGTH, sanitize_text

logger = logging.getLogger("dataops_ai.sync")

SyncStatus = Literal["ok", "connector_error", "skipped_locked", "skipped_unknown_pipeline"]


@dataclass(frozen=True)
class SyncLimits:
    page_size: int = 500
    max_pages_per_poll: int = 20
    watch_max_age: timedelta = timedelta(days=3)
    watch_max_keys: int = 200
    reconciliation_window: timedelta = timedelta(days=7)
    max_attempts: int = 3
    backoff_base_seconds: float = 0.5
    total_budget_seconds: float = 60.0
    lock_lease: timedelta = timedelta(minutes=10)


@dataclass
class SyncResult:
    pipeline_slug: str
    status: SyncStatus
    cycle_seq: int | None = None
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    stale_skipped: int = 0
    rejected: int = 0
    unknown_status: int = 0
    pages: int = 0
    truncated: bool = False
    error: str | None = None
    extra: dict[str, int] = field(default_factory=dict)

    def counters(self) -> dict[str, int]:
        return {
            "fetched": self.fetched,
            "inserted": self.inserted,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "stale_skipped": self.stale_skipped,
            "rejected": self.rejected,
            "unknown_status": self.unknown_status,
            "pages": self.pages,
        }


class _Budget:
    """<=3 attempts per upstream request, <=60 s total per pipeline per run (6 of contract)."""

    def __init__(self, limits: SyncLimits, sleep: Callable[[float], None], clock):
        self.limits, self._sleep, self._clock = limits, sleep, clock
        self._start = clock()

    def call(self, fn: Callable[[], list[Row]]) -> list[Row]:
        attempt = 0
        while True:
            attempt += 1
            try:
                return fn()
            except ConnectorError as exc:
                delay = self.limits.backoff_base_seconds * (2 ** (attempt - 1))
                spent = self._clock() - self._start
                if (
                    not exc.transient
                    or attempt >= self.limits.max_attempts
                    or spent + delay > self.limits.total_budget_seconds
                ):
                    raise
                self._sleep(delay)


def _target(pipeline, credential_reference: str | None) -> ConnectorTarget:
    return ConnectorTarget(
        slug=pipeline.slug,
        run_metadata_table=pipeline.run_metadata_table or "",
        supabase_project_ref=pipeline.supabase_project_ref or "",
        has_run_id_correlator=pipeline.has_run_id_correlator,
        credential_reference=credential_reference,
    )


class SyncEngine:
    def __init__(
        self,
        *,
        lock_engine: Engine,
        session_factory: sessionmaker[Session],
        connector: Connector,
        limits: SyncLimits | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.lock_engine = lock_engine
        self.session_factory = session_factory
        self.connector = connector
        self.limits = limits or SyncLimits()
        self.now = now
        self.sleep = sleep
        self.monotonic = monotonic

    # -- public entry points ------------------------------------------------------------------
    def poll(self, pipeline_id: uuid.UUID) -> SyncResult:
        return self._run(pipeline_id, reconcile=False)

    def reconcile(self, pipeline_id: uuid.UUID) -> SyncResult:
        return self._run(pipeline_id, reconcile=True)

    # -- orchestration ------------------------------------------------------------------------
    def _run(self, pipeline_id: uuid.UUID, *, reconcile: bool) -> SyncResult:
        with self.session_factory() as s:
            pipeline = reg.get_pipeline_by_id_or_slug(s, pipeline_id)
            if pipeline is None or pipeline.is_simulated:
                return SyncResult(str(pipeline_id), "skipped_unknown_pipeline")
            slug = pipeline.slug
            target = _target(pipeline, reg.get_credential_reference(s, pipeline.id))
            job_timeout = pipeline.job_timeout_seconds
        result = SyncResult(slug, "ok")
        with self.lock_engine.connect() as conn:
            if not repo.try_collector_lock(conn, pipeline_id):
                logger.info("collector for %s skipped: another cycle holds the lock", slug)
                result.status = "skipped_locked"
                return result
            try:
                self._locked_cycle(pipeline_id, target, job_timeout, result, reconcile)
            finally:
                try:
                    repo.release_collector_lock(conn, pipeline_id)
                except Exception:  # noqa: BLE001
                    conn.invalidate()  # closing the session releases the advisory lock
                    raise
        return result

    def _locked_cycle(
        self,
        pipeline_id: uuid.UUID,
        target: ConnectorTarget,
        job_timeout: int,
        result: SyncResult,
        reconcile: bool,
    ) -> None:
        # 6.1: sequence taken and committed BEFORE any upstream call.
        with self.session_factory() as s, s.begin():
            seq = repo.reserve_cycle_seq(s, pipeline_id, self.now() + self.limits.lock_lease)
        result.cycle_seq = seq
        budget = _Budget(self.limits, self.sleep, self.monotonic)
        try:
            if reconcile:
                self._reconcile(pipeline_id, target, job_timeout, seq, budget, result)
            else:
                self._poll(pipeline_id, target, job_timeout, seq, budget, result)
        except ConnectorError as exc:
            msg = sanitize_text(f"{type(exc).__name__}: {exc}", POLL_ERROR_MAX_LENGTH) or "error"
            with self.session_factory() as s, s.begin():
                repo.record_poll_failure(s, pipeline_id, self.now(), msg)
            result.status = "connector_error"
            result.error = msg
            return
        except BaseException:
            # Unexpected (non-connector) failure: leave health untouched, clear the diagnostic
            # lease, and let the job layer report it. Committed pages stay committed.
            with self.session_factory() as s, s.begin():
                repo.clear_lock_lease(s, pipeline_id)
            raise
        # Every completed request/response cycle = connector ok (even if runs report failures).
        with self.session_factory() as s, s.begin():
            repo.record_poll_success(s, pipeline_id, self.now())
            if reconcile and not result.truncated:
                repo.record_reconciliation(s, pipeline_id, self.now())

    # -- apply a batch (one transaction) ------------------------------------------------------
    def _apply(
        self,
        pipeline_id: uuid.UUID,
        table: str,
        job_timeout: int,
        rows: list[Row],
        seq: int,
        result: SyncResult,
        *,
        advance_to: int | None = None,
        skip_unchanged_write: bool = False,
    ) -> None:
        now = self.now()
        normalized: list[NormalizedRun] = []
        for raw in rows:
            try:
                normalized.append(
                    normalize_run(table, raw, job_timeout_seconds=job_timeout, now=now)
                )
            except ValueError:
                result.rejected += 1
        result.fetched += len(rows)
        with self.session_factory() as s, s.begin():
            existing = repo.existing_runs(s, pipeline_id, [n.external_run_key for n in normalized])
            source_ids = repo.source_ids_by_key(s, pipeline_id)
            for n in normalized:
                if n.unrecognized_status:
                    result.unknown_status += 1
                prior = existing.get(n.external_run_key)
                if prior is not None:
                    p_hash, p_status, p_seq = prior
                    if p_seq >= seq:
                        result.stale_skipped += 1
                        continue
                    if p_hash == n.content_hash and p_status == n.normalized_status:
                        repo.touch_run_seq(s, pipeline_id, n.external_run_key, seq)
                        result.unchanged += 1
                        continue
                applied = repo.upsert_run(s, pipeline_id, n, seq, source_ids, now)
                if not applied:
                    result.stale_skipped += 1
                elif prior is None:
                    result.inserted += 1
                else:
                    result.updated += 1
            # 6.2: checkpoint in the SAME transaction as the data it covers.
            if advance_to is not None:
                repo.advance_cursor(s, pipeline_id, advance_to)

    # -- poll cycle ---------------------------------------------------------------------------
    def _poll(self, pipeline_id, target, job_timeout, seq, budget: _Budget, result: SyncResult):
        with self.session_factory() as s:
            state = repo.get_sync_state(s, pipeline_id)
            cursor = state.last_seen_external_id if state else None
        lim = self.limits
        for _ in range(lim.max_pages_per_poll):
            rows = budget.call(
                lambda c=cursor: self.connector.fetch_runs_after(target, c, lim.page_size)
            )
            result.pages += 1
            ids = [r["id"] for r in rows if isinstance(r.get("id"), int)]
            max_id = max(ids) if ids else None
            self._apply(
                pipeline_id,
                target.run_metadata_table,
                job_timeout,
                rows,
                seq,
                result,
                advance_to=max_id,
            )
            if max_id is not None:
                cursor = max_id
            if len(rows) < lim.page_size:
                break
        else:
            result.truncated = True  # cap hit; cursor only moved as far as we really got (6.3)
        self._poll_watch_list(pipeline_id, target, job_timeout, seq, budget, result)

    def _poll_watch_list(self, pipeline_id, target, job_timeout, seq, budget, result):
        lim = self.limits
        with self.session_factory() as s:
            keys = repo.open_run_keys(
                s, pipeline_id, self.now() - lim.watch_max_age, lim.watch_max_keys
            )
        if keys:
            rows = budget.call(lambda: self.connector.fetch_runs_by_keys(target, keys))
            self._apply(pipeline_id, target.run_metadata_table, job_timeout, rows, seq, result)
        with self.session_factory() as s, s.begin():
            repo.set_watch_list(
                s,
                pipeline_id,
                repo.open_run_keys(
                    s, pipeline_id, self.now() - lim.watch_max_age, lim.watch_max_keys
                ),
            )

    # -- bounded reconciliation (6.8) ---------------------------------------------------------
    def _reconcile(self, pipeline_id, target, job_timeout, seq, budget: _Budget, result):
        lim = self.limits
        since = self.now() - lim.reconciliation_window
        after: int | None = None
        for _ in range(lim.max_pages_per_poll):
            rows = budget.call(
                lambda a=after: self.connector.fetch_runs_since(target, since, a, lim.page_size)
            )
            result.pages += 1
            ids = [r["id"] for r in rows if isinstance(r.get("id"), int)]
            self._apply(pipeline_id, target.run_metadata_table, job_timeout, rows, seq, result)
            if ids:
                after = max(ids)
            if len(rows) < lim.page_size:
                break
        else:
            result.truncated = True
