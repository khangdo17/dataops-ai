"""Phase 5 entities. Mirrors migration 0009 (checks and triggers live only in the migration)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from dataops_ai.data_plane.models.base import Base

ACTION_TYPES = ("advisory_retry", "force_finalize_stuck_run", "acknowledge_and_monitor")
ACTIVE_ACTION_STATUSES = ("proposed", "approved", "executing")


def _uid(nullable: bool = False) -> Mapped[Any]:
    return mapped_column(UUID(as_uuid=True), nullable=nullable)


def _ts(nullable: bool = True) -> Mapped[Any]:
    return mapped_column(DateTime(timezone=True), nullable=nullable)


def _ref(target: str, nullable: bool = False) -> Mapped[Any]:
    return mapped_column(UUID(as_uuid=True), ForeignKey(target), nullable=nullable)


def _pinned(local: str, table: str, column: str, remote: str) -> ForeignKeyConstraint:
    """Composite (id, is_simulated) foreign key."""
    return ForeignKeyConstraint(
        [column, local],
        [f"{remote}.id", f"{remote}.is_simulated"],
        name=f"fk_{table}_{column}_{remote}",
    )


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )


class RecoveryAction(Base):
    __tablename__ = "recovery_action"
    __table_args__ = (
        UniqueConstraint("id", "is_simulated", name="uq_recovery_action_id_is_simulated"),
        _pinned("is_simulated", "recovery_action", "pipeline_id", "pipeline"),
        _pinned("is_simulated", "recovery_action", "incident_id", "incident"),
        Index("ix_recovery_action_incident_id", "incident_id"),
        Index("ix_recovery_action_status", "status"),
        Index("ix_recovery_action_pipeline_id_created_at", "pipeline_id", "created_at"),
        Index(
            "ux_recovery_action_one_active_per_incident",
            "incident_id",
            unique=True,
            postgresql_where=text("status IN ('proposed', 'approved', 'executing')"),
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    incident_id: Mapped[uuid.UUID] = _uid()
    pipeline_id: Mapped[uuid.UUID] = _uid()
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    action_type: Mapped[str] = mapped_column(Text, nullable=False)
    # stamped by the database trigger; the value given here is always overwritten
    executor: Mapped[str] = mapped_column(Text, nullable=False, default="none")
    status: Mapped[str] = mapped_column(Text, nullable=False, default="proposed")
    proposed_by: Mapped[str] = mapped_column(Text, nullable=False)
    source_investigation_id: Mapped[uuid.UUID | None] = _ref("investigation.id", True)
    target_run_id: Mapped[uuid.UUID | None] = _ref("pipeline_run.id", True)
    affected_source_keys: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list
    )
    params: Mapped[Any] = mapped_column(JSONB, nullable=False, default=dict)
    deep_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    copyable_command: Mapped[str | None] = mapped_column(Text, nullable=True)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_at: Mapped[datetime] = _ts(False)
    approved_at: Mapped[datetime | None] = _ts()
    approved_by: Mapped[uuid.UUID | None] = _ref("operator_account.id", True)
    rejected_at: Mapped[datetime | None] = _ts()
    rejected_by: Mapped[uuid.UUID | None] = _ref("operator_account.id", True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    executed_at: Mapped[datetime | None] = _ts()
    executed_by: Mapped[uuid.UUID | None] = _ref("operator_account.id", True)
    execution_attestation: Mapped[str | None] = mapped_column(Text, nullable=True)
    validated_at: Mapped[datetime | None] = _ts()
    validation_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    validation_detail: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class RecoveryAuditEvent(Base):
    __tablename__ = "recovery_audit_event"
    __table_args__ = (
        UniqueConstraint("seq", name="uq_recovery_audit_event_seq"),
        _pinned("is_simulated", "recovery_audit_event", "recovery_action_id", "recovery_action"),
        _pinned("is_simulated", "recovery_audit_event", "pipeline_id", "pipeline"),
        Index(
            "ix_recovery_audit_event_recovery_action_id_occurred_at",
            "recovery_action_id",
            "occurred_at",
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    recovery_action_id: Mapped[uuid.UUID] = _uid()
    pipeline_id: Mapped[uuid.UUID] = _uid()
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    from_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    to_status: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[Any] = mapped_column(JSONB, nullable=False, default=dict)
    tx_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("txid_current()")
    )
    occurred_at: Mapped[datetime] = _ts(False)


class SimulationRun(Base):
    __tablename__ = "simulation_run"
    __table_args__ = (
        _pinned("pipeline_is_simulated", "simulation_run", "pipeline_id", "pipeline"),
    )

    id: Mapped[uuid.UUID] = _pk()
    scenario_key: Mapped[str] = mapped_column(Text, nullable=False)
    pipeline_id: Mapped[uuid.UUID] = _uid()
    pipeline_is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="completed")
    started_by: Mapped[uuid.UUID] = _ref("operator_account.id")
    started_at: Mapped[datetime] = _ts(False)
    resulting_incident_id: Mapped[uuid.UUID | None] = _ref("incident.id", True)
    cleaned_up_at: Mapped[datetime | None] = _ts()
