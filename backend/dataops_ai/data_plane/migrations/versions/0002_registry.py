"""Phase 2: pipeline, source, pipeline_connector_credential (docs/DATA_MODEL.md section 3).

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_UUID_PK = dict(server_default=sa.text("gen_random_uuid()"), nullable=False)


def _ts(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "pipeline",
        sa.Column("id", postgresql.UUID(as_uuid=True), **_UUID_PK),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("repo_url", sa.Text(), nullable=True),
        sa.Column("supabase_project_ref", sa.Text(), nullable=True),
        sa.Column("run_metadata_table", sa.Text(), nullable=True),
        sa.Column("declared_schedule", sa.Text(), nullable=False),
        sa.Column("declared_schedule_interval_seconds", sa.Integer(), nullable=False),
        sa.Column("job_timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("has_run_id_correlator", sa.Boolean(), nullable=False),
        sa.Column(
            "partial_streak_threshold", sa.Integer(), server_default=sa.text("3"), nullable=False
        ),
        # ADR 0009 documented extension.
        sa.Column("freshness_threshold_seconds", sa.Integer(), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_pipeline"),
        sa.UniqueConstraint("slug", name="uq_pipeline_slug"),
        sa.UniqueConstraint("id", "is_simulated", name="uq_pipeline_id_is_simulated"),
        sa.CheckConstraint("is_simulated = false OR slug LIKE 'sim\\_%'", name="simulated_slug"),
        sa.CheckConstraint(
            "is_simulated = true OR (repo_url IS NOT NULL AND supabase_project_ref IS NOT NULL "
            "AND run_metadata_table IS NOT NULL)",
            name="real_identity",
        ),
        sa.CheckConstraint(
            "declared_schedule_interval_seconds > 0 AND job_timeout_seconds > 0 "
            "AND freshness_threshold_seconds > 0 AND partial_streak_threshold > 0",
            name="positive_thresholds",
        ),
    )

    op.create_table(
        "source",
        sa.Column("id", postgresql.UUID(as_uuid=True), **_UUID_PK),
        sa.Column("pipeline_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("is_optional", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_source"),
        sa.ForeignKeyConstraint(
            ["pipeline_id"], ["pipeline.id"], name="fk_source_pipeline_id_pipeline"
        ),
        sa.UniqueConstraint("pipeline_id", "key", name="uq_source_pipeline_id_key"),
    )

    op.create_table(
        "pipeline_connector_credential",
        sa.Column("id", postgresql.UUID(as_uuid=True), **_UUID_PK),
        sa.Column("pipeline_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("pipeline_is_simulated", sa.Boolean(), nullable=False),
        sa.Column("secret_reference", sa.Text(), nullable=False),
        sa.Column("credential_kind", sa.Text(), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_pipeline_connector_credential"),
        sa.UniqueConstraint("pipeline_id", name="uq_pipeline_connector_credential_pipeline_id"),
        sa.ForeignKeyConstraint(
            ["pipeline_id", "pipeline_is_simulated"],
            ["pipeline.id", "pipeline.is_simulated"],
            name="fk_pipeline_connector_credential_pipeline_id_pipeline",
        ),
        sa.CheckConstraint("pipeline_is_simulated = false", name="real_only"),
        sa.CheckConstraint(
            "secret_reference ~ '^[A-Z][A-Z0-9_]{2,63}$'",
            name="secret_reference",
        ),
        sa.CheckConstraint(
            "credential_kind IN ('supabase_anon_key', 'supabase_scoped_read_role')",
            name="credential_kind",
        ),
    )


def downgrade() -> None:
    op.drop_table("pipeline_connector_credential")
    op.drop_table("source")
    op.drop_table("pipeline")
