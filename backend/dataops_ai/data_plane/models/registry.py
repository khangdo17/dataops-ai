"""Phase 2 entities (docs/DATA_MODEL.md sections 3, 6, 7.2). Mirrors migrations 0002/0003."""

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
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from dataops_ai.data_plane.models.base import Base

NORMALIZED_STATUSES = ("running", "succeeded", "partial", "failed", "stuck", "unknown")
CREDENTIAL_KINDS = ("supabase_anon_key", "supabase_scoped_read_role")
SECRET_REFERENCE_RE = r"^[A-Z][A-Z0-9_]{2,63}$"  # noqa: S105 - an env-var-name pattern


def _now() -> datetime:
    return datetime.now(UTC)


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )


def _created() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=text("now()")
    )


class Pipeline(Base):
    __tablename__ = "pipeline"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_pipeline_slug"),
        UniqueConstraint("id", "is_simulated", name="uq_pipeline_id_is_simulated"),
        CheckConstraint("is_simulated = false OR slug LIKE 'sim\\_%'", name="simulated_slug"),
        CheckConstraint(
            "is_simulated = true OR (repo_url IS NOT NULL AND supabase_project_ref IS NOT NULL "
            "AND run_metadata_table IS NOT NULL)",
            name="real_identity",
        ),
        CheckConstraint(
            "declared_schedule_interval_seconds > 0 AND job_timeout_seconds > 0 "
            "AND freshness_threshold_seconds > 0 AND partial_streak_threshold > 0",
            name="positive_thresholds",
        ),
        CheckConstraint(
            "connector_unavailable_threshold >= 1", name="connector_unavailable_threshold"
        ),
        CheckConstraint("partial_streak_threshold >= 2", name="partial_streak_min"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    repo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    supabase_project_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_metadata_table: Mapped[str | None] = mapped_column(Text, nullable=True)
    declared_schedule: Mapped[str] = mapped_column(Text, nullable=False)
    declared_schedule_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    job_timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    has_run_id_correlator: Mapped[bool] = mapped_column(Boolean, nullable=False)
    partial_streak_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default=text("3")
    )
    freshness_threshold_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    connector_unavailable_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default=text("3")
    )
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
        server_default=text("now()"),
    )


class Source(Base):
    __tablename__ = "source"
    __table_args__ = (UniqueConstraint("pipeline_id", "key", name="uq_source_pipeline_id_key"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    pipeline_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline.id"), nullable=False
    )
    key: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    is_optional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class PipelineConnectorCredential(Base):
    """A credential *reference* (env var name) only; never a secret value."""

    __tablename__ = "pipeline_connector_credential"
    __table_args__ = (
        UniqueConstraint("pipeline_id", name="uq_pipeline_connector_credential_pipeline_id"),
        ForeignKeyConstraint(
            ["pipeline_id", "pipeline_is_simulated"],
            ["pipeline.id", "pipeline.is_simulated"],
            name="fk_pipeline_connector_credential_pipeline_id_pipeline",
        ),
        CheckConstraint("pipeline_is_simulated = false", name="real_only"),
        CheckConstraint(f"secret_reference ~ '{SECRET_REFERENCE_RE}'", name="secret_reference"),
        CheckConstraint(
            "credential_kind IN ('supabase_anon_key', 'supabase_scoped_read_role')",
            name="credential_kind",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    pipeline_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    pipeline_is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    secret_reference: Mapped[str] = mapped_column(Text, nullable=False)
    credential_kind: Mapped[str] = mapped_column(Text, nullable=False)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
        server_default=text("now()"),
    )


class PipelineRun(Base):
    __tablename__ = "pipeline_run"
    __table_args__ = (
        UniqueConstraint(
            "pipeline_id", "external_run_key", name="uq_pipeline_run_pipeline_id_external_run_key"
        ),
        ForeignKeyConstraint(
            ["pipeline_id", "is_simulated"],
            ["pipeline.id", "pipeline.is_simulated"],
            name="fk_pipeline_run_pipeline_id_pipeline",
        ),
        CheckConstraint(
            "normalized_status IN ('running', 'succeeded', 'partial', 'failed', 'stuck', "
            "'unknown')",
            name="normalized_status",
        ),
        Index("ix_pipeline_run_pipeline_id_started_at", "pipeline_id", text("started_at DESC")),
        Index("ix_pipeline_run_pipeline_id_external_id", "pipeline_id", "external_id"),
        Index(
            "ix_pipeline_run_open",
            "pipeline_id",
            postgresql_where=text("normalized_status IN ('running', 'stuck')"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    pipeline_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    external_run_key: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw_status: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_status: Mapped[str] = mapped_column(Text, nullable=False)
    rows_processed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rows_failed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_error_detail: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    source_payload: Mapped[Any] = mapped_column(JSONB, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    # operator bookkeeping (force_finalize_stuck_run); never written by the sync engine
    manually_closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_applied_cycle_seq: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    synced_at: Mapped[datetime] = _created()
    created_at: Mapped[datetime] = _created()


class PipelineRunSourceResult(Base):
    __tablename__ = "pipeline_run_source_result"
    __table_args__ = (
        UniqueConstraint(
            "pipeline_run_id", "source_id", name="uq_pipeline_run_source_result_run_source"
        ),
        Index("ix_pipeline_run_source_result_source_id", "source_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    pipeline_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline_run.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    api_calls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rows_written: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)


class SyncState(Base):
    __tablename__ = "sync_state"
    __table_args__ = (
        CheckConstraint("connector_health IN ('ok', 'error')", name="connector_health"),
        CheckConstraint(
            "last_poll_status IS NULL OR last_poll_status IN ('ok', 'error')",
            name="last_poll_status",
        ),
    )

    pipeline_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline.id"), primary_key=True
    )
    last_seen_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    next_cycle_seq: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=1, server_default=text("1")
    )
    open_run_watch_list: Mapped[Any] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    last_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_poll_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_poll_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_reconciliation_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    collector_lock_held_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    connector_health: Mapped[str] = mapped_column(
        Text, nullable=False, default="ok", server_default=text("'ok'")
    )
    consecutive_poll_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    last_successful_poll_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
