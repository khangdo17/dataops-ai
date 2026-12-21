"""Job registry: name -> spec. Later phases register collectors/detectors here."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from dataops_ai.jobs import collection, detection, maintenance
from dataops_ai.jobs.context import JobContext

JobFunc = Callable[[JobContext], dict[str, int]]


@dataclass(frozen=True)
class JobSpec:
    name: str
    func: JobFunc
    interval_minutes: int  # cadence used by the local scheduler; external cron mirrors it
    description: str


JOBS: dict[str, JobSpec] = {
    spec.name: spec
    for spec in (
        JobSpec(
            name="purge-expired-refresh-tokens",
            func=lambda ctx: maintenance.purge_expired_refresh_tokens(ctx.session_factory),
            interval_minutes=60,
            description="Delete refresh tokens expired for more than a day.",
        ),
        JobSpec(
            name="collect-metadata",
            func=collection.collect_metadata,
            interval_minutes=30,
            description="Poll both pipelines' run metadata (no-op unless COLLECTION_ENABLED).",
        ),
        JobSpec(
            name="reconcile-metadata",
            func=collection.reconcile_metadata,
            interval_minutes=1440,
            description="Bounded trailing-window reconciliation of run metadata.",
        ),
        JobSpec(
            name="detect-incidents",
            func=detection.detect_incidents,
            interval_minutes=30,
            description="Deterministic incident detection over synced metadata "
            "(no-op unless COLLECTION_ENABLED).",
        ),
    )
}
