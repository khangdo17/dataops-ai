"""Phase 4 entities: knowledge base, investigation, LLM ledger. Mirrors migrations 0006/0007.

Triggers (citation guard, llm_usage guard), the HNSW indexes and the schema-qualified ``vector``
columns live only in the migrations. The ORM never writes the ``embedding`` columns: the
repository does that with explicit SQL (schema-qualified casts); the mapped attribute is
deferred and exists so the metadata matches the migrated schema.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, deferred, mapped_column
from sqlalchemy.types import UserDefinedType

from dataops_ai.data_plane.models.base import Base

CORPORA = ("technical_docs", "pipeline_config")
ORIGINS = ("real", "synthetic")
INVESTIGATION_STATUSES = ("pending", "running", "completed", "failed")
ACTIVE_STATUSES = ("pending", "running")
OUTCOMES = ("hypotheses", "insufficient_evidence", "degraded")
CONFIDENCE_LEVELS = ("low", "medium", "high")
USAGE_PURPOSES = ("investigation", "embedding_index", "embedding_query", "eval")
USAGE_STATUSES = ("reserved", "settled", "uncertain", "released")
PROVIDERS = ("offline", "openai")
EMBEDDING_DIMENSIONS = 1536


class Vector(UserDefinedType):
    """pgvector ``vector(n)`` for metadata/reflection only (values travel as text literals)."""

    cache_ok = True

    def __init__(self, dim: int = EMBEDDING_DIMENSIONS) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:  # noqa: ARG002
        return f"vector({self.dim})"


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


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


_EMBEDDING_CHECKS = (
    CheckConstraint(
        "(embedding IS NULL) = (embedding_model IS NULL) "
        "AND (embedding IS NULL) = (embedding_dimensions IS NULL)",
        name="embedding_complete",
    ),
    CheckConstraint(
        "embedding_dimensions IS NULL OR embedding_dimensions = 1536", name="embedding_dimensions"
    ),
)


class KnowledgeBaseDocument(Base):
    __tablename__ = "knowledge_base_document"
    __table_args__ = (
        UniqueConstraint("corpus", "source_path", name="uq_knowledge_base_document_corpus"),
        CheckConstraint(_in("corpus", CORPORA), name="corpus"),
        CheckConstraint("source_path <> ''", name="source_path_nonempty"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    corpus: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str] = mapped_column(Text, nullable=False)
    pipeline_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline.id"), nullable=True
    )
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    last_refreshed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    created_at: Mapped[datetime] = _created()


class KnowledgeBaseChunk(Base):
    __tablename__ = "knowledge_base_chunk"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_knowledge_base_chunk_document_id"),
        CheckConstraint("chunk_index >= 0 AND token_count >= 0", name="nonnegative"),
        *_EMBEDDING_CHECKS,
        Index("ix_knowledge_base_chunk_document_id", "document_id"),
        Index("ix_knowledge_base_chunk_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_knowledge_base_chunk_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_base_document.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_breadcrumb: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_hash: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[Any] = deferred(mapped_column(Vector(), nullable=True))
    embedding_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_dimensions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english'::regconfig, heading_breadcrumb || ' ' || chunk_text)",
            persisted=True,
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = _created()


class IncidentResolutionSummary(Base):
    __tablename__ = "incident_resolution_summary"
    __table_args__ = (
        UniqueConstraint("origin", "content_hash", name="uq_incident_resolution_summary_origin"),
        UniqueConstraint("incident_id", name="uq_incident_resolution_summary_incident_id"),
        CheckConstraint(_in("origin", ORIGINS), name="origin"),
        CheckConstraint(
            "(origin = 'real') = (incident_id IS NOT NULL)", name="origin_real_iff_incident"
        ),
        CheckConstraint(
            _in(
                "incident_type",
                (
                    "run_failed",
                    "run_stuck",
                    "run_partial_streak",
                    "freshness_sla_breach",
                    "schema_drift",
                    "connector_unavailable",
                ),
            ),
            name="incident_type",
        ),
        *_EMBEDDING_CHECKS,
        Index("ix_incident_resolution_summary_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_incident_resolution_summary_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incident.id"), nullable=True
    )
    pipeline_slug: Mapped[str] = mapped_column(Text, nullable=False)
    incident_type: Mapped[str] = mapped_column(Text, nullable=False)
    symptom_summary: Mapped[str] = mapped_column(Text, nullable=False)
    root_cause_summary: Mapped[str] = mapped_column(Text, nullable=False)
    resolution_summary: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Any] = deferred(mapped_column(Vector(), nullable=True))
    embedding_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_dimensions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english'::regconfig, incident_type || ' ' || symptom_summary "
            "|| ' ' || root_cause_summary || ' ' || resolution_summary)",
            persisted=True,
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = _created()


class Investigation(Base):
    __tablename__ = "investigation"
    __table_args__ = (
        ForeignKeyConstraint(
            ["incident_id", "is_simulated"],
            ["incident.id", "incident.is_simulated"],
            name="fk_investigation_incident_id_incident",
        ),
        CheckConstraint("trigger = 'manual'", name="trigger_manual_only"),
        CheckConstraint(_in("status", INVESTIGATION_STATUSES), name="status"),
        CheckConstraint("outcome IS NULL OR " + _in("outcome", OUTCOMES), name="outcome"),
        CheckConstraint(
            "(outcome IS NOT NULL) = (status = 'completed')", name="outcome_iff_completed"
        ),
        CheckConstraint(_in("provider", PROVIDERS), name="provider"),
        CheckConstraint(
            "confidence_level IS NULL OR " + _in("confidence_level", CONFIDENCE_LEVELS),
            name="confidence_level",
        ),
        CheckConstraint(
            "status <> 'failed' OR error_code IS NOT NULL", name="failed_has_error_code"
        ),
        CheckConstraint("attempt_count >= 0 AND provider_calls >= 0", name="counts_nonnegative"),
        CheckConstraint("cache_key <> '' AND evidence_snapshot_hash <> ''", name="keys_nonempty"),
        Index("ix_investigation_incident_id_created_at", "incident_id", "created_at"),
        Index(
            "ux_investigation_one_active_per_incident",
            "incident_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
        Index(
            "ux_investigation_one_completed_per_cache_key",
            "cache_key",
            unique=True,
            postgresql_where=text(
                "status = 'completed' AND outcome IN ('hypotheses', 'insufficient_evidence')"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    pipeline_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    trigger: Mapped[str] = mapped_column(
        Text, nullable=False, default="manual", server_default=text("'manual'")
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="pending", server_default=text("'pending'")
    )
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("operator_account.id"), nullable=True
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[str] = mapped_column(Text, nullable=False)
    corpus_version: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_snapshot_hash: Mapped[str] = mapped_column(Text, nullable=False)
    cache_key: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    retrieved: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    citation_validation: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    confidence_level: Mapped[str | None] = mapped_column(Text, nullable=True)
    uncertainty_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    provider_calls: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = _created()


class LlmUsage(Base):
    __tablename__ = "llm_usage"
    __table_args__ = (
        CheckConstraint(_in("purpose", USAGE_PURPOSES), name="purpose"),
        CheckConstraint(_in("kind", ("chat", "embedding")), name="kind"),
        CheckConstraint(_in("provider", PROVIDERS), name="provider"),
        CheckConstraint(_in("status", USAGE_STATUSES), name="status"),
        CheckConstraint("status <> 'settled' OR actual_usd IS NOT NULL", name="settled_has_actual"),
        CheckConstraint(
            "reserved_usd >= 0 AND (actual_usd IS NULL OR actual_usd >= 0)",
            name="money_nonnegative",
        ),
        CheckConstraint(
            "coalesce(input_tokens, 0) >= 0 AND coalesce(cached_input_tokens, 0) >= 0 "
            "AND coalesce(output_tokens, 0) >= 0 AND coalesce(reasoning_tokens, 0) >= 0",
            name="tokens_nonnegative",
        ),
        Index("ix_llm_usage_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    investigation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("investigation.id"), nullable=True
    )
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="reserved", server_default=text("'reserved'")
    )
    reserved_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=Decimal(0), server_default=text("0")
    )
    actual_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    overrun: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created()
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmModelPrice(Base):
    __tablename__ = "llm_model_price"
    __table_args__ = (
        CheckConstraint(_in("kind", ("chat", "embedding")), name="kind"),
        CheckConstraint(
            "input_per_mtok >= 0 AND coalesce(cached_input_per_mtok, 0) >= 0 "
            "AND coalesce(output_per_mtok, 0) >= 0",
            name="nonnegative",
        ),
    )

    model: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    input_per_mtok: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    cached_input_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    output_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=text("now()")
    )


class LlmSetting(Base):
    __tablename__ = "llm_setting"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint(
            "daily_budget_usd >= 0 AND monthly_budget_usd >= 0 AND eval_budget_usd >= 0 "
            "AND max_concurrent >= 0 AND max_starts_per_minute >= 0 "
            "AND max_starts_per_hour >= 0 AND max_per_incident_per_hour >= 0",
            name="nonnegative",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    daily_budget_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=Decimal(0), server_default=text("0")
    )
    monthly_budget_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=Decimal(0), server_default=text("0")
    )
    eval_budget_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=Decimal(0), server_default=text("0")
    )
    max_concurrent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    max_starts_per_minute: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    max_starts_per_hour: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    max_per_incident_per_hour: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=text("now()")
    )


EVAL_RUN_STATUSES = ("planned", "running", "paused", "completed", "stopped", "failed")
EVAL_ITEM_STATUSES = ("pending", "sending", "done", "failed", "uncertain", "skipped")


class EvalRun(Base):
    """A resumable evaluation run (migration 0008)."""

    __tablename__ = "eval_run"
    __table_args__ = (
        UniqueConstraint("name", name="uq_eval_run_name"),
        CheckConstraint(_in("status", EVAL_RUN_STATUSES), name="status"),
        CheckConstraint(_in("kind", ("live", "rehearsal")), name="kind"),
        CheckConstraint("max_requests > 0 AND max_usd >= 0", name="limits_positive"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="planned", server_default=text("'planned'")
    )
    stop_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan_hash: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    max_requests: Mapped[int] = mapped_column(Integer, nullable=False)
    max_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    resume_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class EvalRunItem(Base):
    __tablename__ = "eval_run_item"
    __table_args__ = (
        UniqueConstraint("run_id", "item_key", name="uq_eval_run_item_run_id_item_key"),
        CheckConstraint(_in("status", EVAL_ITEM_STATUSES), name="status"),
        CheckConstraint("status <> 'done' OR result IS NOT NULL", name="done_has_result"),
        CheckConstraint("attempts >= 0", name="attempts_nonnegative"),
        Index("ix_eval_run_item_run_id_position", "run_id", "position"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("eval_run.id"), nullable=False
    )
    item_key: Mapped[str] = mapped_column(Text, nullable=False)
    phase: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="pending", server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    usage_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("llm_usage.id"), nullable=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
