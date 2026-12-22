"""Phase 4: knowledge base (documents, chunks, incident resolution summaries) + pgvector.

Revision ID: 0006
Revises: 0005

pgvector lives in one schema (``public`` when it exists); every use below is schema-qualified so
the migration also works when ``search_path`` does not include it (per-test schemas). The
extension is shared database state and is deliberately NOT dropped on downgrade.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

CORPORA = ("technical_docs", "pipeline_config")
ORIGINS = ("real", "synthetic")
INCIDENT_TYPES = (
    "run_failed",
    "run_stuck",
    "run_partial_streak",
    "freshness_sla_breach",
    "schema_drift",
    "connector_unavailable",
)


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _ts(name: str, nullable: bool = False, default: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("now()") if default else None,
        nullable=nullable,
    )


def _vector_schema() -> str:
    conn = op.get_bind()
    find = sa.text(
        "select n.nspname from pg_extension e join pg_namespace n on n.oid = e.extnamespace "
        "where e.extname = 'vector'"
    )
    found = conn.execute(find).scalar()
    if found is None:
        has_public = conn.execute(
            sa.text("select 1 from pg_namespace where nspname = 'public'")
        ).scalar()
        op.execute(
            "CREATE EXTENSION IF NOT EXISTS vector" + (" SCHEMA public" if has_public else "")
        )
        found = conn.execute(find).scalar()
    return str(found)


def _add_embedding(table: str, vschema: str) -> None:
    op.execute(f'ALTER TABLE {table} ADD COLUMN embedding "{vschema}".vector(1536)')
    op.create_check_constraint(
        "embedding_complete",
        table,
        "(embedding IS NULL) = (embedding_model IS NULL) "
        "AND (embedding IS NULL) = (embedding_dimensions IS NULL)",
    )
    op.create_check_constraint(
        "embedding_dimensions",
        table,
        "embedding_dimensions IS NULL OR embedding_dimensions = 1536",
    )


def upgrade() -> None:
    vschema = _vector_schema()

    op.create_table(
        "knowledge_base_document",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("corpus", sa.Text(), nullable=False),
        sa.Column("source_type", sa.Text(), nullable=False),
        sa.Column("pipeline_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_path", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        _ts("last_refreshed_at"),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_base_document"),
        sa.UniqueConstraint("corpus", "source_path", name="uq_knowledge_base_document_corpus"),
        sa.ForeignKeyConstraint(
            ["pipeline_id"], ["pipeline.id"], name="fk_knowledge_base_document_pipeline_id_pipeline"
        ),
        sa.CheckConstraint(_in("corpus", CORPORA), name="corpus"),
        sa.CheckConstraint("source_path <> ''", name="source_path_nonempty"),
    )

    op.create_table(
        "knowledge_base_chunk",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("heading_breadcrumb", sa.Text(), nullable=False),
        sa.Column("chunk_text", sa.Text(), nullable=False),
        sa.Column("chunk_hash", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("embedding_model", sa.Text(), nullable=True),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=True),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('english'::regconfig, heading_breadcrumb || ' ' || chunk_text)",
                persisted=True,
            ),
            nullable=False,
        ),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_base_chunk"),
        sa.UniqueConstraint(
            "document_id", "chunk_index", name="uq_knowledge_base_chunk_document_id"
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["knowledge_base_document.id"],
            name="fk_knowledge_base_chunk_document_id_knowledge_base_document",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("chunk_index >= 0 AND token_count >= 0", name="nonnegative"),
    )
    _add_embedding("knowledge_base_chunk", vschema)
    op.create_index("ix_knowledge_base_chunk_document_id", "knowledge_base_chunk", ["document_id"])
    op.create_index(
        "ix_knowledge_base_chunk_tsv", "knowledge_base_chunk", ["tsv"], postgresql_using="gin"
    )
    op.execute(
        "CREATE INDEX ix_knowledge_base_chunk_embedding_hnsw ON knowledge_base_chunk "
        f'USING hnsw (embedding "{vschema}".vector_cosine_ops)'
    )

    op.create_table(
        "incident_resolution_summary",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("incident_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pipeline_slug", sa.Text(), nullable=False),
        sa.Column("incident_type", sa.Text(), nullable=False),
        sa.Column("symptom_summary", sa.Text(), nullable=False),
        sa.Column("root_cause_summary", sa.Text(), nullable=False),
        sa.Column("resolution_summary", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.Text(), nullable=True),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=True),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('english'::regconfig, incident_type || ' ' || symptom_summary "
                "|| ' ' || root_cause_summary || ' ' || resolution_summary)",
                persisted=True,
            ),
            nullable=False,
        ),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_incident_resolution_summary"),
        sa.UniqueConstraint("origin", "content_hash", name="uq_incident_resolution_summary_origin"),
        sa.UniqueConstraint("incident_id", name="uq_incident_resolution_summary_incident_id"),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incident.id"],
            name="fk_incident_resolution_summary_incident_id_incident",
        ),
        sa.CheckConstraint(_in("origin", ORIGINS), name="origin"),
        sa.CheckConstraint(
            "(origin = 'real') = (incident_id IS NOT NULL)", name="origin_real_iff_incident"
        ),
        sa.CheckConstraint(_in("incident_type", INCIDENT_TYPES), name="incident_type"),
    )
    _add_embedding("incident_resolution_summary", vschema)
    op.create_index(
        "ix_incident_resolution_summary_tsv",
        "incident_resolution_summary",
        ["tsv"],
        postgresql_using="gin",
    )
    op.execute(
        "CREATE INDEX ix_incident_resolution_summary_embedding_hnsw "
        "ON incident_resolution_summary "
        f'USING hnsw (embedding "{vschema}".vector_cosine_ops)'
    )


def downgrade() -> None:
    op.drop_table("incident_resolution_summary")
    op.drop_table("knowledge_base_chunk")
    op.drop_table("knowledge_base_document")
    # The vector extension is shared database state; intentionally left installed.
