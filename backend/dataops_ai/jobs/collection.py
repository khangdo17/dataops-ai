"""Metadata collection jobs (Phase 2): ``collect-metadata`` and ``reconcile-metadata``.

One execution covers both pipelines sequentially; a failure on one is recorded and does not
skip the other. Honors COLLECTION_ENABLED (kill switch) and CONNECTOR_MODE. Idempotent:
re-running is safe (stale-update guard + idempotent upserts); delivery is at-least-once.
No incident logic here (Phase 3).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from dataops_ai.data_plane.collectors.base import Connector
from dataops_ai.data_plane.collectors.fixture import FixtureConnector
from dataops_ai.data_plane.collectors.http import HttpConnector
from dataops_ai.data_plane.repository import registry as reg
from dataops_ai.data_plane.sync import SyncEngine, SyncResult
from dataops_ai.jobs.context import JobContext

logger = logging.getLogger("dataops_ai.jobs.collection")


class CollectionFailed(RuntimeError):
    """Raised after all pipelines were attempted if any hit an unexpected (non-connector) error."""


def default_connector(ctx: JobContext) -> Connector:
    if ctx.connector_factory is not None:
        return ctx.connector_factory()
    if ctx.settings.connector_mode == "http":
        return HttpConnector(allow_upstream_access=ctx.settings.allow_upstream_access)
    return FixtureConnector()


def _run(ctx: JobContext, op: Callable[[SyncEngine, object], SyncResult]) -> dict[str, int]:
    if not ctx.settings.collection_enabled:
        return {"skipped_disabled": 1}
    connector = default_connector(ctx)
    engine = SyncEngine(
        lock_engine=ctx.lock_engine,
        session_factory=ctx.session_factory,
        connector=connector,
        now=ctx.now,
    )
    totals: dict[str, int] = {
        "pipelines_ok": 0,
        "pipelines_connector_error": 0,
        "pipelines_skipped_locked": 0,
        "pipelines_failed": 0,
        "fetched": 0,
        "inserted": 0,
        "updated": 0,
        "unchanged": 0,
        "stale_skipped": 0,
        "rejected": 0,
        "unknown_status": 0,
    }
    try:
        with ctx.session_factory() as s:
            ids = [(p.id, p.slug) for p in reg.list_collectable_pipelines(s)]
        for pid, slug in ids:
            try:
                res = op(engine, pid)
            except Exception:  # noqa: BLE001 - isolate pipelines from each other
                logger.exception("collection for %s failed unexpectedly", slug)
                totals["pipelines_failed"] += 1
                continue
            key = {
                "ok": "pipelines_ok",
                "connector_error": "pipelines_connector_error",
                "skipped_locked": "pipelines_skipped_locked",
            }.get(res.status)
            if key:
                totals[key] += 1
            for name, value in res.counters().items():
                if name in totals:
                    totals[name] += value
    finally:
        close = getattr(connector, "close", None)
        if close:
            close()
    if totals["pipelines_failed"]:
        logger.error("collection finished with failures: %s", totals)
        raise CollectionFailed(f"{totals['pipelines_failed']} pipeline(s) failed")
    return totals


def collect_metadata(ctx: JobContext) -> dict[str, int]:
    return _run(ctx, lambda e, pid: e.poll(pid))


def reconcile_metadata(ctx: JobContext) -> dict[str, int]:
    return _run(ctx, lambda e, pid: e.reconcile(pid))
