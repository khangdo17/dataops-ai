"""Pure detection rules: ``evaluate(facts, cfg, now) -> Evaluation``.

No I/O, no wall clock: ``now`` is injected. Thresholds and severities come only from the
``PipelineFacts`` / ``DetectorConfig`` handed in. See docs/PHASE3_CONTRACT.md section 4.
Suspension (gate != observable) yields "unknown", never "healthy": nothing fires, nothing clears.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from dataops_ai.control_plane.detection.config import DetectorConfig
from dataops_ai.control_plane.detection.facts import PipelineFacts, RunFact

# Fixed identity namespace for deterministic dedup keys (not a threshold).
KEY_NAMESPACE = uuid.UUID("5d0a3b1e-8c0f-4f5e-9a57-3f1c2d4e6a10")

GATE_OBSERVABLE = "observable"
GATE_CONNECTOR = "connector_unavailable"
GATE_NEVER = "never_observed"
GATE_STALE = "stale_observation"

CLEARING_RUN_STATUSES = ("succeeded", "partial", "failed")


@dataclass(frozen=True)
class Finding:
    type: str
    dedup_key: str
    severity: str
    summary: str
    evidence: dict[str, Any]
    triggering_run_id: uuid.UUID | None = None


@dataclass(frozen=True)
class Clear:
    incident_id: uuid.UUID
    type: str
    reason: str
    auto_resolve: bool = False


@dataclass(frozen=True)
class Evaluation:
    gate: str
    findings: tuple[Finding, ...] = ()
    clears: tuple[Clear, ...] = field(default=())


def _key(*parts: object) -> str:
    return str(uuid.uuid5(KEY_NAMESPACE, "|".join(str(p) for p in parts)))


def _safe(text: str, cap: int = 80) -> str:
    return "".join(ch for ch in text if ch.isprintable())[:cap]


def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat() if ts else None


def gate_for(facts: PipelineFacts, cfg: DetectorConfig, now: datetime) -> str:
    if facts.consecutive_poll_failures >= facts.connector_unavailable_threshold:
        return GATE_CONNECTOR
    if facts.last_successful_poll_at is None:
        return GATE_NEVER
    if now - facts.last_successful_poll_at > cfg.max_poll_age:
        return GATE_STALE
    return GATE_OBSERVABLE


def _streak(facts: PipelineFacts) -> list[RunFact]:
    block: list[RunFact] = []
    for run in facts.streak_prefix:
        if run.normalized_status != "partial":
            break
        block.append(run)
    return block  # newest first


def evaluate(facts: PipelineFacts, cfg: DetectorConfig, now: datetime) -> Evaluation:
    gate = gate_for(facts, cfg, now)
    if gate == GATE_CONNECTOR:
        rule = cfg.rule("connector_unavailable")
        if rule is None:
            return Evaluation(gate)
        p = facts.last_successful_poll_at
        return Evaluation(
            gate,
            findings=(
                Finding(
                    type="connector_unavailable",
                    dedup_key=_key(facts.pipeline_id, "connector_unavailable", _iso(p) or "never"),
                    severity=rule.severity,
                    summary="DataOps cannot observe this pipeline: repeated failed metadata syncs",
                    evidence={
                        "consecutive_poll_failures": facts.consecutive_poll_failures,
                        "threshold": facts.connector_unavailable_threshold,
                        "last_successful_poll_at": _iso(p),
                    },
                ),
            ),
        )
    if gate != GATE_OBSERVABLE:
        return Evaluation(gate)

    findings: list[Finding] = []
    cutoff = now - cfg.run_age_limit
    candidates = sorted(
        (r for r in facts.candidate_runs if r.started_at >= cutoff),
        key=lambda r: (r.started_at, str(r.id)),
        reverse=True,
    )

    for rule_type in ("run_failed", "run_stuck"):
        rule = cfg.rule(rule_type)
        if rule is None:
            continue
        status = "failed" if rule_type == "run_failed" else "stuck"
        for run in candidates:
            if run.normalized_status == status and not run.manually_closed:
                findings.append(
                    Finding(
                        type=rule_type,
                        dedup_key=str(run.id),
                        severity=rule.severity,
                        summary=f"Pipeline run {status}",
                        evidence={
                            "run_id": str(run.id),
                            "run_started_at": _iso(run.started_at),
                            "normalized_status": status,
                        },
                        triggering_run_id=run.id,
                    )
                )

    rule = cfg.rule("run_partial_streak")
    if rule is not None:
        block = _streak(facts)
        threshold = facts.partial_streak_threshold
        if len(block) >= threshold and block[0].started_at >= cutoff:
            first, newest = block[-1], block[0]
            findings.append(
                Finding(
                    type="run_partial_streak",
                    dedup_key=_key(facts.pipeline_id, "partial_streak", first.id),
                    severity=rule.severity,
                    summary=f"{len(block)} consecutive partial runs",
                    evidence={
                        "streak_length": len(block),
                        "threshold": threshold,
                        "first_run_id": str(first.id),
                        "newest_run_id": str(newest.id),
                        "streak_newest_started_at": _iso(newest.started_at),
                    },
                    triggering_run_id=newest.id,
                )
            )

    rule = cfg.rule("freshness_sla_breach")
    ref = None
    if facts.last_success is not None:
        ref = facts.last_success.ended_at or facts.last_success.started_at
        age = now - ref
    else:
        age = now - facts.created_at
    threshold_s = facts.freshness_threshold_seconds
    breached = age.total_seconds() > threshold_s
    if rule is not None and breached:
        findings.append(
            Finding(
                type="freshness_sla_breach",
                dedup_key=_key(facts.pipeline_id, "freshness", _iso(ref) or "never"),
                severity=rule.severity,
                summary="No successful run within the freshness threshold",
                evidence={
                    "age_seconds": int(age.total_seconds()),
                    "threshold_seconds": threshold_s,
                    "last_success_ref": _iso(ref),
                },
                triggering_run_id=facts.last_success.id if facts.last_success else None,
            )
        )

    rule = cfg.rule("schema_drift")
    if rule is not None:
        newest_by_status: dict[str, RunFact] = {}
        for run in candidates:  # newest first
            if run.normalized_status == "unknown":
                newest_by_status.setdefault(run.raw_status, run)
        for raw, run in newest_by_status.items():
            digest = hashlib.sha256(f"unrecognized status: {raw}".encode()).hexdigest()
            findings.append(
                Finding(
                    type="schema_drift",
                    dedup_key=_key(facts.pipeline_id, "schema_drift", digest),
                    severity=rule.severity,
                    summary=f"Unrecognized run status '{_safe(raw)}'",
                    evidence={"raw_status": _safe(raw), "newest_run_id": str(run.id)},
                    triggering_run_id=run.id,
                )
            )

    return Evaluation(
        gate, findings=tuple(findings), clears=tuple(_clears(facts, cfg, ref, breached))
    )


def _clears(
    facts: PipelineFacts, cfg: DetectorConfig, ref: datetime | None, breached: bool
) -> list[Clear]:
    out: list[Clear] = []
    for inc in facts.open_incidents:
        if inc.type == "run_stuck":
            status = (
                facts.trigger_run_status.get(inc.triggering_run_id)
                if inc.triggering_run_id
                else None
            )
            if status in CLEARING_RUN_STATUSES:
                rule = cfg.rules.get("run_stuck")
                out.append(
                    Clear(
                        inc.id,
                        inc.type,
                        f"triggering run now has terminal status '{status}'",
                        auto_resolve=bool(rule and rule.auto_resolve_on_clear),
                    )
                )
        elif inc.type == "run_partial_streak":
            newest = inc.evidence.get("streak_newest_started_at")
            ls = facts.last_success
            if newest and ls is not None and ls.started_at > datetime.fromisoformat(newest):
                out.append(Clear(inc.id, inc.type, "a later run succeeded"))
        elif inc.type == "freshness_sla_breach":
            if facts.last_success is not None and not breached and ref is not None:
                out.append(
                    Clear(inc.id, inc.type, "last success is within the freshness threshold")
                )
        elif inc.type == "connector_unavailable":
            if facts.consecutive_poll_failures == 0:
                out.append(Clear(inc.id, inc.type, "metadata sync succeeds again"))
        # run_failed and schema_drift are never cleared by the system
    return out
