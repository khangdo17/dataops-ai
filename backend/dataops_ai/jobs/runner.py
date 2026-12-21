"""Run one job under a per-job Postgres advisory lock.

Guarantees (and non-guarantees):
* Two concurrent runs of the SAME job never execute at once, regardless of who started them
  (local scheduler, GitHub Actions, a human): the loser reports `skipped_locked`.
* The lock is session-level, so it needs an unpooled (direct) connection. It is released when
  the connection closes, including after a crash.
* Delivery is at-least-once: a failed run is simply retried by the next trigger. Jobs must be
  idempotent; the runner does not retry internally and makes no exactly-once claim.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.api.config import DatabaseSettings
from dataops_ai.jobs.context import JobContext
from dataops_ai.jobs.registry import JOBS

logger = logging.getLogger("dataops_ai.jobs")

Status = Literal["ok", "skipped_locked", "failed"]


@dataclass(frozen=True)
class JobResult:
    name: str
    status: Status
    detail: dict[str, int] | str | None = None


def lock_key(name: str) -> int:
    """Stable signed 64-bit advisory-lock key derived from the job name."""
    digest = hashlib.sha256(f"dataops_ai.job:{name}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def pooled_url_reason(url) -> str | None:
    """Why `url` looks like a transaction-pooled endpoint, or None.

    Session-level advisory locks are only meaningful on a session-stable connection. Behind a
    transaction pooler (Neon `-pooler` host, pgbouncer on 6543) the lock can be taken on one
    server backend and the unlock land on another, leaking the lock and wedging the job as
    `skipped_locked`. Heuristic only: it cannot prove a URL is direct (ADR 0010).
    """
    host = (getattr(url, "host", None) or "").lower()
    port = getattr(url, "port", None)
    query = str(getattr(url, "query", "")).lower()
    if "-pooler" in host or "pooler." in host:
        return f"lock connection host '{host}' looks like a pooled endpoint"
    if port == 6543:
        return "lock connection uses port 6543 (pgbouncer transaction pooling)"
    if "pgbouncer" in query:
        return "lock connection URL carries a pgbouncer parameter"
    return None


def run_job(
    name: str,
    lock_engine: Engine,
    session_factory: sessionmaker[Session],
    settings: DatabaseSettings | None = None,
    connector_factory=None,
) -> JobResult:
    if name not in JOBS:
        raise KeyError(f"unknown job: {name}")
    pooled = pooled_url_reason(lock_engine.url)
    if pooled:
        logger.error(
            "job %s refused: %s; set DATABASE_URL_DIRECT to the unpooled URL", name, pooled
        )
        return JobResult(name, "failed", "pooled_lock_connection")
    with lock_engine.connect() as conn:
        got = conn.execute(
            text("select pg_try_advisory_lock(:k)"), {"k": lock_key(name)}
        ).scalar_one()
        conn.commit()
        if not got:
            logger.info("job %s skipped: another run holds the lock", name)
            return JobResult(name, "skipped_locked")
        try:
            ctx = JobContext(
                session_factory=session_factory,
                lock_engine=lock_engine,
                settings=settings or DatabaseSettings(),
                connector_factory=connector_factory,
            )
            detail = JOBS[name].func(ctx)
            logger.info("job %s ok: %s", name, detail)
            return JobResult(name, "ok", detail)
        except Exception as exc:  # noqa: BLE001 - report, let the next trigger retry
            logger.exception("job %s failed", name)
            return JobResult(name, "failed", type(exc).__name__)
        finally:
            conn.execute(text("select pg_advisory_unlock(:k)"), {"k": lock_key(name)})
            conn.commit()
