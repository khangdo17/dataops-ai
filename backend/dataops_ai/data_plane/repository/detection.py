"""Detection configuration + the read queries the detector needs (sole SQL issuer).

Thresholds and severities live in the database (``pipeline`` columns, ``detection_rule_config``,
``detection_setting``); the DEFAULT_* tables below exist only to *seed* those rows
idempotently (migration 0005 seeds them too; ``registry seed`` re-seeds after a TRUNCATE).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import (
    TERMINAL_STATES,
    DetectionRuleConfig,
    DetectionSetting,
    Incident,
    Pipeline,
    PipelineRun,
    SyncState,
)

# seed-only (owner-approved defaults, ADR 0011): (severity, auto_resolve_on_clear)
DEFAULT_RULES: dict[str, tuple[str, bool]] = {
    "run_failed": ("critical", False),
    "run_stuck": ("critical", True),
    "run_partial_streak": ("warning", False),
    "freshness_sla_breach": ("critical", False),
    "schema_drift": ("critical", False),
    "connector_unavailable": ("critical", False),
}


def seed_detection_defaults(session: Session) -> bool:
    """Insert missing rule/setting rows; never overwrites operator changes."""
    created = False
    for rule, (severity, auto) in DEFAULT_RULES.items():
        got = session.scalar(
            insert(DetectionRuleConfig)
            .values(rule_type=rule, severity=severity, enabled=True, auto_resolve_on_clear=auto)
            .on_conflict_do_nothing(index_elements=["rule_type"])
            .returning(DetectionRuleConfig.rule_type)
        )
        created = created or got is not None
    got = session.scalar(
        insert(DetectionSetting)
        .values(id=1)
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(DetectionSetting.id)
    )
    return created or got is not None


def load_rule_configs(session: Session) -> dict[str, DetectionRuleConfig]:
    return {r.rule_type: r for r in session.scalars(select(DetectionRuleConfig))}


def load_setting(session: Session) -> DetectionSetting | None:
    return session.get(DetectionSetting, 1)


def set_rule(
    session: Session,
    rule_type: str,
    *,
    severity: str | None = None,
    enabled: bool | None = None,
    auto_resolve: bool | None = None,
) -> bool:
    values: dict[str, object] = {}
    if severity is not None:
        values["severity"] = severity
    if enabled is not None:
        values["enabled"] = enabled
    if auto_resolve is not None:
        values["auto_resolve_on_clear"] = auto_resolve
    if not values:
        return session.get(DetectionRuleConfig, rule_type) is not None
    values["updated_at"] = func.now()
    res = session.execute(
        update(DetectionRuleConfig)
        .where(DetectionRuleConfig.rule_type == rule_type)
        .values(**values)
    )
    return bool(res.rowcount)


def set_setting(
    session: Session,
    *,
    max_poll_age_seconds: int | None = None,
    run_age_limit_seconds: int | None = None,
) -> bool:
    values: dict[str, object] = {}
    if max_poll_age_seconds is not None:
        values["max_poll_age_seconds"] = max_poll_age_seconds
    if run_age_limit_seconds is not None:
        values["run_age_limit_seconds"] = run_age_limit_seconds
    if not values:
        return True
    values["updated_at"] = func.now()
    return bool(
        session.execute(
            update(DetectionSetting).where(DetectionSetting.id == 1).values(**values)
        ).rowcount
    )


def set_thresholds(
    session: Session,
    slug: str,
    *,
    partial_streak: int | None = None,
    connector_failures: int | None = None,
) -> bool:
    values: dict[str, object] = {}
    if partial_streak is not None:
        values["partial_streak_threshold"] = partial_streak
    if connector_failures is not None:
        values["connector_unavailable_threshold"] = connector_failures
    if not values:
        return session.scalar(select(Pipeline.id).where(Pipeline.slug == slug)) is not None
    values["updated_at"] = func.now()
    return bool(
        session.execute(update(Pipeline).where(Pipeline.slug == slug).values(**values)).rowcount
    )


# -- detector reads --------------------------------------------------------------------------
def list_detectable_pipeline_ids(session: Session) -> list[uuid.UUID]:
    """Real, non-simulated pipelines only (the detector never evaluates simulated ones)."""
    return list(
        session.scalars(
            select(Pipeline.id).where(Pipeline.is_simulated.is_(False)).order_by(Pipeline.slug)
        )
    )


def lock_pipeline(
    session: Session, pipeline_id: uuid.UUID, *, simulated: bool = False
) -> Pipeline | None:
    """First statement of a detection transaction: serializes detectors per pipeline."""
    return session.scalar(
        select(Pipeline)
        .where(Pipeline.id == pipeline_id, Pipeline.is_simulated.is_(simulated))
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def get_sync_state(session: Session, pipeline_id: uuid.UUID) -> SyncState | None:
    return session.get(SyncState, pipeline_id)


def candidate_runs(session: Session, pipeline_id: uuid.UUID, since: datetime) -> list[PipelineRun]:
    return list(
        session.scalars(
            select(PipelineRun)
            .where(PipelineRun.pipeline_id == pipeline_id, PipelineRun.started_at >= since)
            .order_by(PipelineRun.started_at.desc(), PipelineRun.id.asc())
        )
    )


def iter_non_running_runs(
    session: Session, pipeline_id: uuid.UUID, *, batch: int = 100
) -> Iterator[PipelineRun]:
    """Non-running runs, newest first: (started_at DESC, external_id DESC NULLS LAST, id)."""
    offset = 0
    while True:
        rows = list(
            session.scalars(
                select(PipelineRun)
                .where(
                    PipelineRun.pipeline_id == pipeline_id,
                    PipelineRun.normalized_status != "running",
                )
                .order_by(
                    PipelineRun.started_at.desc(),
                    PipelineRun.external_id.desc().nulls_last(),
                    PipelineRun.id.asc(),
                )
                .limit(batch)
                .offset(offset)
            )
        )
        yield from rows
        if len(rows) < batch:
            return
        offset += batch


def latest_succeeded_run(session: Session, pipeline_id: uuid.UUID) -> PipelineRun | None:
    return session.scalar(
        select(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline_id, PipelineRun.normalized_status == "succeeded")
        .order_by(PipelineRun.started_at.desc(), PipelineRun.id.asc())
        .limit(1)
    )


def runs_by_ids(session: Session, ids: list[uuid.UUID]) -> list[PipelineRun]:
    if not ids:
        return []
    return list(session.scalars(select(PipelineRun).where(PipelineRun.id.in_(ids))))


def uncleared_open_incidents(session: Session, pipeline_id: uuid.UUID) -> list[Incident]:
    return list(
        session.scalars(
            select(Incident).where(
                Incident.pipeline_id == pipeline_id,
                Incident.lifecycle_state.notin_(TERMINAL_STATES),
                Incident.condition_cleared_at.is_(None),
            )
        )
    )
