"""The only executor a simulated incident can have. Writes synthetic rows and nothing else.

Imports no real action handler, collector or connector (ADR 0004 / SYSTEM_DESIGN 12).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import Pipeline, RecoveryAction
from dataops_ai.data_plane.repository import simulation as sim_repo

OUTCOMES = ("recover", "fail")


def run(session: Session, pipeline: Pipeline, action: RecoveryAction, now: datetime) -> None:
    """Write the follow-up run a retry would have produced."""
    failing = action.params.get("simulated_outcome") == "fail"
    keys = sim_repo.source_keys(session, pipeline.id)
    broken = set(action.affected_source_keys or keys)
    statuses = {k: ("failed" if failing and k in broken else "succeeded") for k in keys}
    sim_repo.set_observation(session, pipeline, failures=0, last_success_at=now + timedelta(1e-5))
    sim_repo.add_run(
        session,
        pipeline,
        status="failed" if failing else "succeeded",
        started_at=now + timedelta(seconds=1),
        duration_seconds=30,
        source_statuses=statuses,
        error_summary="simulated retry failed again" if failing else None,
    )
