"""Phase 3 entities: incident, incident_event, detection config. Mirrors migrations 0004/0005.

Triggers and the deferred constraint trigger live only in the migration (not representable
in the metadata); see docs/PHASE3_CONTRACT.md section 3.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from dataops_ai.data_plane.models.base import Base

INCIDENT_TYPES = (
    "run_failed",
    "run_stuck",
    "run_partial_streak",
    "freshness_sla_breach",
    "schema_drift",
    "connector_unavailable",
)
EPISODE_TYPES = ("freshness_sla_breach", "run_partial_streak", "connector_unavailable")
SEVERITIES = ("info", "warning", "critical")
LIFECYCLE_STATES = (
    "detected",
    "investigating",
    "root_cause_identified",
    "recovery_proposed",
    "recovery_approved",
    "recovery_executing",
    "recovery_failed",
    "recovery_validated",
    "resolved",
    "closed_no_action",
    "reopened",
)
TERMINAL_STATES = ("resolved", "closed_no_action")
EVENT_TYPES = (
    "detected",
    "comment",
    "acknowledged",
    "unacknowledged",
    "condition_cleared",
    "condition_recurred",
    "episode_extended",
    "reopened",
    "resolved",
    "closed_no_action",
    "investigation_started",
    "hypothesis",
    "action_taken",
)


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _now() -> datetime:
    return datetime.now(UTC)


class Incident(Base):
    __tablename__ = "incident"
    __table_args__ = (
        UniqueConstraint(
            "pipeline_id", "type", "dedup_key", name="uq_incident_pipeline_id_type_dedup_key"
        ),
        UniqueConstraint("id", "is_simulated", name="uq_incident_id_is_simulated"),
        ForeignKeyConstraint(
            ["pipeline_id", "is_simulated"],
            ["pipeline.id", "pipeline.is_simulated"],
            name="fk_incident_pipeline_id_pipeline",
        ),
        CheckConstraint(_in("type", INCIDENT_TYPES), name="type"),
        CheckConstraint(_in("severity", SEVERITIES), name="severity"),
        CheckConstraint(_in("status", ("open", "acknowledged", "resolved")), name="status"),
        CheckConstraint(_in("lifecycle_state", LIFECYCLE_STATES), name="lifecycle_state"),
        CheckConstraint("dedup_key <> ''", name="dedup_key_nonempty"),
        CheckConstraint(
            "status = CASE WHEN lifecycle_state IN ('resolved', 'closed_no_action') "
            "THEN 'resolved' WHEN acknowledged_at IS NOT NULL THEN 'acknowledged' "
            "ELSE 'open' END",
            name="status_consistent",
        ),
        CheckConstraint("(resolved_at IS NOT NULL) = (status = 'resolved')", name="resolved_at"),
        CheckConstraint(
            "(acknowledged_at IS NULL) = (acknowledged_by IS NULL)", name="acknowledged_pair"
        ),
        Index("ix_incident_pipeline_id_detected_at", "pipeline_id", "detected_at"),
        Index(
            "ux_incident_one_open_episode",
            "pipeline_id",
            "type",
            unique=True,
            postgresql_where=text(
                "type IN ('freshness_sla_breach', 'run_partial_streak', 'connector_unavailable') "
                "AND lifecycle_state NOT IN ('resolved', 'closed_no_action') "
                "AND condition_cleared_at IS NULL"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    pipeline_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    triggering_pipeline_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline_run.id"), nullable=True
    )
    type: Mapped[str] = mapped_column(Text, nullable=False)
    dedup_key: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="open")
    lifecycle_state: Mapped[str] = mapped_column(Text, nullable=False, default="detected")
    acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("operator_account.id"), nullable=True
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    condition_cleared_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[Any] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=text("now()")
    )


class IncidentEvent(Base):
    __tablename__ = "incident_event"
    __table_args__ = (
        UniqueConstraint("seq", name="uq_incident_event_seq"),
        ForeignKeyConstraint(
            ["incident_id", "is_simulated"],
            ["incident.id", "incident.is_simulated"],
            name="fk_incident_event_incident_id_incident",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("event_type", EVENT_TYPES), name="event_type"),
        CheckConstraint("actor ~ '^(system|ai_agent|human:[0-9a-f-]{36})$'", name="actor"),
        CheckConstraint(
            "from_state IS NULL OR " + _in("from_state", LIFECYCLE_STATES), name="from_state"
        ),
        CheckConstraint(
            "to_state IS NULL OR " + _in("to_state", LIFECYCLE_STATES), name="to_state"
        ),
        Index("ix_incident_event_incident_id_occurred_at", "incident_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    # total order of events (identity; same-transaction events share occurred_at)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    incident_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    from_state: Mapped[str | None] = mapped_column(Text, nullable=True)
    to_state: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[Any] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # server default only (txid_current()); the application never sets it.
    tx_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("txid_current()")
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=text("now()")
    )


class DetectionRuleConfig(Base):
    __tablename__ = "detection_rule_config"
    __table_args__ = (
        CheckConstraint(_in("rule_type", INCIDENT_TYPES), name="rule_type"),
        CheckConstraint(_in("severity", SEVERITIES), name="severity"),
        CheckConstraint(
            "NOT auto_resolve_on_clear OR rule_type = 'run_stuck'",
            name="auto_resolve_run_stuck_only",
        ),
    )

    rule_type: Mapped[str] = mapped_column(Text, primary_key=True)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    auto_resolve_on_clear: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
        server_default=text("now()"),
    )


class DetectionSetting(Base):
    __tablename__ = "detection_setting"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("max_poll_age_seconds > 0 AND run_age_limit_seconds > 0", name="positive"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    max_poll_age_seconds: Mapped[int] = mapped_column(
        nullable=False, default=5400, server_default=text("5400")
    )
    run_age_limit_seconds: Mapped[int] = mapped_column(
        nullable=False, default=86400, server_default=text("86400")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
        server_default=text("now()"),
    )
