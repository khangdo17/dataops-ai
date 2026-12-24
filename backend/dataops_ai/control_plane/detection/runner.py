"""Thin I/O around the pure rules: load facts, evaluate, apply, one transaction per pipeline.

Detection is at-least-once and idempotent; duplicate rows are prevented by
``UNIQUE (pipeline_id, type, dedup_key)`` and the ``ux_incident_one_open_episode`` partial
unique index, and detectors serialize per pipeline on the pipeline row lock.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.control_plane.detection.config import DetectorConfig, RuleConfig
from dataops_ai.control_plane.detection.facts import OpenIncidentFact, PipelineFacts, RunFact
from dataops_ai.control_plane.detection.rules import (
    GATE_CONNECTOR,
    GATE_NEVER,
    GATE_STALE,
    evaluate,
)
from dataops_ai.control_plane.incidents.lifecycle import ApplyCounts, apply_evaluation
from dataops_ai.data_plane.models import PipelineRun
from dataops_ai.data_plane.repository import detection as repo

logger = logging.getLogger("dataops_ai.detection")

Clock = Callable[[], datetime]


class DetectionConfigMissing(RuntimeError):
    """detection_setting row absent (run `registry seed`)."""


@dataclass
class DetectionSummary:
    pipelines_evaluated: int = 0
    pipelines_failed: int = 0
    suspended_connector: int = 0
    suspended_stale: int = 0
    suspended_never_observed: int = 0
    counts: ApplyCounts = field(default_factory=ApplyCounts)

    def as_detail(self) -> dict[str, int]:
        out = {
            "pipelines_evaluated": self.pipelines_evaluated,
            "pipelines_failed": self.pipelines_failed,
            "suspended_connector": self.suspended_connector,
            "suspended_stale": self.suspended_stale,
            "suspended_never_observed": self.suspended_never_observed,
        }
        out.update({k: getattr(self.counts, k) for k in self.counts.__dataclass_fields__})
        return out


def load_config(session: Session) -> DetectorConfig:
    setting = repo.load_setting(session)
    if setting is None:
        raise DetectionConfigMissing("detection_setting is empty")
    rules = {
        r.rule_type: RuleConfig(r.severity, r.enabled, r.auto_resolve_on_clear)
        for r in repo.load_rule_configs(session).values()
    }
    return DetectorConfig(
        rules,
        max_poll_age=timedelta(seconds=setting.max_poll_age_seconds),
        run_age_limit=timedelta(seconds=setting.run_age_limit_seconds),
    )


def _fact(run: PipelineRun) -> RunFact:
    return RunFact(
        run.id,
        run.external_id,
        run.started_at,
        run.ended_at,
        run.normalized_status,
        run.raw_status,
        run.manually_closed_at is not None,
    )


def load_facts(session: Session, pipeline, cfg: DetectorConfig, now: datetime) -> PipelineFacts:
    pid = pipeline.id
    sync = repo.get_sync_state(session, pid)
    prefix: list[RunFact] = []
    for run in repo.iter_non_running_runs(session, pid):
        prefix.append(_fact(run))
        if run.normalized_status != "partial":
            break
    last_success = repo.latest_succeeded_run(session, pid)
    open_rows = repo.uncleared_open_incidents(session, pid)
    stuck_ids = [
        i.triggering_pipeline_run_id
        for i in open_rows
        if i.type == "run_stuck" and i.triggering_pipeline_run_id
    ]
    status = {r.id: r.normalized_status for r in repo.runs_by_ids(session, stuck_ids)}
    return PipelineFacts(
        pipeline_id=pid,
        slug=pipeline.slug,
        created_at=pipeline.created_at,
        freshness_threshold_seconds=pipeline.freshness_threshold_seconds,
        partial_streak_threshold=pipeline.partial_streak_threshold,
        connector_unavailable_threshold=pipeline.connector_unavailable_threshold,
        consecutive_poll_failures=sync.consecutive_poll_failures if sync else 0,
        last_successful_poll_at=sync.last_successful_poll_at if sync else None,
        candidate_runs=tuple(
            _fact(r) for r in repo.candidate_runs(session, pid, now - cfg.run_age_limit)
        ),
        streak_prefix=tuple(prefix),
        last_success=_fact(last_success) if last_success else None,
        open_incidents=tuple(
            OpenIncidentFact(
                i.id, i.type, i.dedup_key, i.triggering_pipeline_run_id, dict(i.evidence or {})
            )
            for i in open_rows
        ),
        trigger_run_status=status,
    )


def detect_pipeline(
    session_factory: sessionmaker[Session],
    pipeline_id: uuid.UUID,
    cfg: DetectorConfig,
    now: datetime,
) -> tuple[str, ApplyCounts]:
    """One transaction: lock the pipeline row, evaluate, apply. Returns (gate, counts)."""
    with session_factory() as session, session.begin():
        pipeline = repo.lock_pipeline(session, pipeline_id)
        if pipeline is None:
            return "skipped", ApplyCounts()
        facts = load_facts(session, pipeline, cfg, now)
        evaluation = evaluate(facts, cfg, now)
        return evaluation.gate, apply_evaluation(session, pipeline_id, evaluation, now)


def run_detection(session_factory: sessionmaker[Session], clock: Clock) -> DetectionSummary:
    now = clock()
    with session_factory() as session:
        cfg = load_config(session)
        ids = repo.list_detectable_pipeline_ids(session)
    summary = DetectionSummary()
    for pid in ids:
        try:
            gate, counts = detect_pipeline(session_factory, pid, cfg, now)
        except Exception:  # noqa: BLE001 - isolate pipelines from each other
            logger.exception("detection for pipeline %s failed", pid)
            summary.pipelines_failed += 1
            continue
        if gate == "skipped":
            continue
        summary.pipelines_evaluated += 1
        if gate == GATE_CONNECTOR:
            summary.suspended_connector += 1
        elif gate == GATE_STALE:
            summary.suspended_stale += 1
        elif gate == GATE_NEVER:
            summary.suspended_never_observed += 1
        summary.counts.add(counts)
    return summary
