"""Evidence builder: a typed allowlist is the only way data reaches a prompt or an embedding.

Only the fields named below are ever read and serialized (incident type/severity/summary and a
scalar allowlist of its evidence, the triggering run, per-source results, the last <= 10 runs,
``sync_state`` health, the last <= 10 incident events). Credential tables, raw upstream payloads
(``source_payload``/``raw_error_detail``) and anything else are never touched. Free text passes the
second sanitizer pass. Ids ``E1..En`` are assigned deterministically in priority order; excess
blocks are dropped from the low-priority end, never truncated mid-block.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import Incident
from dataops_ai.data_plane.repository import incidents as inc_repo
from dataops_ai.data_plane.repository import runs as runs_repo
from dataops_ai.intelligence_plane.evidence.sanitizer import sanitize

# scalar keys of ``incident.evidence`` that may be rendered (detection facts, Phase 3)
INCIDENT_EVIDENCE_KEYS = (
    "run_id",
    "run_started_at",
    "normalized_status",
    "streak_length",
    "threshold",
    "first_run_id",
    "newest_run_id",
    "streak_newest_started_at",
    "age_seconds",
    "threshold_seconds",
    "last_success_ref",
    "raw_status",
    "consecutive_poll_failures",
    "last_successful_poll_at",
)
HISTORY_LIMIT = 10
EVENT_LIMIT = 10
FIELD_CAP = 200


@dataclass(frozen=True)
class EvidenceSet:
    blocks: list[dict[str, Any]]
    snapshot_hash: str
    dropped: int

    def ids(self) -> set[str]:
        return {b["id"] for b in self.blocks}


def snapshot_hash(blocks: list[dict[str, Any]]) -> str:
    canon = json.dumps(blocks, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canon.encode()).hexdigest()


def _iso(v: datetime | None) -> str:
    return "none" if v is None else v.isoformat()


def _kv(pairs: list[tuple[str, Any]]) -> str:
    return " ".join(f"{k}={v}" for k, v in pairs if v is not None)


def _scalar(v: Any) -> Any:
    if isinstance(v, bool | int | float):
        return v
    if isinstance(v, str):
        return sanitize(v, FIELD_CAP)
    return None  # nested/unknown shapes are not serializable on purpose


def build_evidence(
    session: Session, incident: Incident, *, max_blocks: int, pipeline_slug: str | None = None
) -> EvidenceSet:
    origin = "synthetic" if incident.is_simulated else "live"
    pending: list[dict[str, Any]] = []

    def add(btype: str, richness: str, table: str, ref_id: Any, text: str) -> None:
        pending.append(
            {
                "type": btype,
                "source_ref": {"table": table, "id": None if ref_id is None else str(ref_id)},
                "richness": richness,
                "origin": origin,
                "text": sanitize(text),
            }
        )

    ev = incident.evidence if isinstance(incident.evidence, dict) else {}
    facts = [(k, _scalar(ev[k])) for k in INCIDENT_EVIDENCE_KEYS if k in ev]
    add(
        "incident",
        "structured",
        "incident",
        incident.id,
        _kv(
            [
                ("type", incident.type),
                ("severity", incident.severity),
                ("lifecycle_state", incident.lifecycle_state),
                ("detected_at", _iso(incident.detected_at)),
                ("summary", repr(sanitize(incident.summary, FIELD_CAP))),
                *facts,
            ]
        ),
    )

    observability_only = incident.type == "connector_unavailable"
    sync = runs_repo.get_sync_state(session, incident.pipeline_id)
    if sync is not None:
        add(
            "sync_state",
            "structured",
            "sync_state",
            incident.pipeline_id,
            _kv(
                [
                    ("connector_health", sync.connector_health),
                    ("consecutive_poll_failures", sync.consecutive_poll_failures),
                    ("last_poll_status", sync.last_poll_status),
                    (
                        "last_poll_error",
                        repr(sanitize(sync.last_poll_error, FIELD_CAP))
                        if sync.last_poll_error
                        else None,
                    ),
                    ("last_poll_at", _iso(sync.last_poll_at)),
                    ("last_successful_poll_at", _iso(sync.last_successful_poll_at)),
                ]
            ),
        )
    if observability_only:
        add(
            "connector",
            "structured",
            "sync_state",
            incident.pipeline_id,
            "credential reference is an environment variable name; its status is not visible "
            "to DataOps AI",
        )
    else:
        if incident.type == "freshness_sla_breach":
            add(
                "freshness",
                "structured",
                "incident",
                incident.id,
                _kv(
                    [
                        (k, _scalar(ev.get(k)))
                        for k in ("age_seconds", "threshold_seconds", "last_success_ref")
                    ]
                ),
            )
        run = None
        if incident.triggering_pipeline_run_id is not None:
            run = runs_repo.get_run(
                session, incident.pipeline_id, incident.triggering_pipeline_run_id
            )
        if run is not None:
            add(
                "triggering_run",
                "structured",
                "pipeline_run",
                run.id,
                _kv(
                    [
                        ("status", run.normalized_status),
                        ("raw_status", repr(sanitize(run.raw_status, FIELD_CAP))),
                        ("started_at", _iso(run.started_at)),
                        ("ended_at", _iso(run.ended_at)),
                        ("duration_ms", run.duration_ms),
                        ("rows_processed", run.rows_processed),
                        ("rows_failed", run.rows_failed),
                        (
                            "error_summary",
                            repr(sanitize(run.error_summary, FIELD_CAP))
                            if run.error_summary
                            else None,
                        ),
                    ]
                ),
            )
            results = runs_repo.list_run_sources(session, run.id)
            if results:
                detailed = any(
                    r.error_message or r.rows_written is not None or r.api_calls is not None
                    for r, _ in results
                )
                add(
                    "source_results",
                    "structured" if detailed else "coarse",
                    "pipeline_run_source_result",
                    run.id,
                    "; ".join(
                        _kv(
                            [
                                (s.key, r.status),
                                ("rows_written", r.rows_written),
                                ("api_calls", r.api_calls),
                                (
                                    "error",
                                    repr(sanitize(r.error_message, FIELD_CAP))
                                    if r.error_message
                                    else None,
                                ),
                            ]
                        )
                        for r, s in results
                    ),
                )
        history = runs_repo.list_runs(session, incident.pipeline_id, limit=HISTORY_LIMIT)
        if history:
            add(
                "run_history",
                "structured",
                "pipeline_run",
                None,
                "; ".join(
                    f"{h.started_at.isoformat()} {h.normalized_status}"
                    + (f" rows={h.rows_processed}" if h.rows_processed is not None else "")
                    for h in history
                ),
            )
    # The AI's own events are not evidence (and would change the snapshot hash after every run,
    # defeating the cache key), so they are excluded.
    events = [
        e for e in inc_repo.list_events(session, incident.id, limit=500) if e.actor != "ai_agent"
    ][-EVENT_LIMIT:]
    if events:
        add(
            "incident_events",
            "coarse",
            "incident_event",
            incident.id,
            "; ".join(
                f"{e.occurred_at.isoformat()} {e.event_type} by {e.actor.split(':')[0]}"
                for e in events
            ),
        )

    kept = pending[:max_blocks]
    blocks = [{"id": f"E{i}", **b} for i, b in enumerate(kept, 1)]
    return EvidenceSet(blocks, snapshot_hash(blocks), len(pending) - len(kept))
