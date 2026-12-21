"""Job registry: name -> spec. Later phases register collectors/detectors here."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.jobs import maintenance

JobFunc = Callable[[sessionmaker[Session]], dict[str, int]]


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
            func=maintenance.purge_expired_refresh_tokens,
            interval_minutes=60,
            description="Delete refresh tokens expired for more than a day.",
        ),
    )
}
