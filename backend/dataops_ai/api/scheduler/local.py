"""APScheduler wrapper. Starts ONLY when SCHEDULER_MODE=local; a no-op otherwise.

Single ownership: MVP is one process (docs/SYSTEM_DESIGN.md §14). `max_instances=1` + `coalesce`
stop a slow run from piling up in this process; the advisory lock in `run_job` covers overlap
with any other trigger.
"""

from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.api.config import Settings
from dataops_ai.jobs.registry import JOBS
from dataops_ai.jobs.runner import run_job


def build_scheduler(
    lock_engine: Engine, session_factory: sessionmaker[Session]
) -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="UTC")
    for spec in JOBS.values():
        scheduler.add_job(
            run_job,
            IntervalTrigger(minutes=spec.interval_minutes),
            args=[spec.name, lock_engine, session_factory],
            id=spec.name,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=spec.interval_minutes * 60,
            replace_existing=True,
        )
    return scheduler


def maybe_start_scheduler(
    settings: Settings, lock_engine: Engine, session_factory: sessionmaker[Session]
) -> BackgroundScheduler | None:
    if settings.scheduler_mode != "local":
        return None
    scheduler = build_scheduler(lock_engine, session_factory)
    scheduler.start()
    return scheduler
