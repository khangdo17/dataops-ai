"""Phase 2: pipeline_run, pipeline_run_source_result, sync_state (DATA_MODEL sections 3, 6, 7.2).

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _ts(name: str, nullable: bool = False, default: bool = True) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("now()") if default else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "pipeline_run",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("pipeline_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("external_run_key", sa.Text(), nullable=False),
        sa.Column("external_id", sa.BigInteger(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("raw_status", sa.Text(), nullable=False),
        sa.Column("normalized_status", sa.Text(), nullable=False),
        sa.Column("rows_processed", sa.Integer(), nullable=True),
        sa.Column("rows_failed", sa.Integer(), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("raw_error_detail", postgresql.JSONB(), nullable=True),
        sa.Column("source_payload", postgresql.JSONB(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column(
            "last_applied_cycle_seq", sa.BigInteger(), server_default=sa.text("0"), nullable=False
        ),
        _ts("synced_at"),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_pipeline_run"),
        sa.UniqueConstraint(
            "pipeline_id", "external_run_key", name="uq_pipeline_run_pipeline_id_external_run_key"
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_id", "is_simulated"],
            ["pipeline.id", "pipeline.is_simulated"],
            name="fk_pipeline_run_pipeline_id_pipeline",
        ),
        sa.CheckConstraint(
            "normalized_status IN ('running', 'succeeded', 'partial', 'failed', 'stuck', "
            "'unknown')",
            name="normalized_status",
        ),
    )
    op.create_index(
        "ix_pipeline_run_pipeline_id_started_at",
        "pipeline_run",
        ["pipeline_id", sa.text("started_at DESC")],
    )
    op.create_index(
        "ix_pipeline_run_pipeline_id_external_id", "pipeline_run", ["pipeline_id", "external_id"]
    )
    op.create_index(
        "ix_pipeline_run_open",
        "pipeline_run",
        ["pipeline_id"],
        postgresql_where=sa.text("normalized_status IN ('running', 'stuck')"),
    )

    op.create_table(
        "pipeline_run_source_result",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("pipeline_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("api_calls", sa.Integer(), nullable=True),
        sa.Column("rows_written", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_pipeline_run_source_result"),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_run.id"],
            name="fk_pipeline_run_source_result_pipeline_run_id_pipeline_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"], ["source.id"], name="fk_pipeline_run_source_result_source_id_source"
        ),
        sa.UniqueConstraint(
            "pipeline_run_id", "source_id", name="uq_pipeline_run_source_result_run_source"
        ),
    )
    op.create_index(
        "ix_pipeline_run_source_result_source_id", "pipeline_run_source_result", ["source_id"]
    )

    op.create_table(
        "sync_state",
        sa.Column("pipeline_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("last_seen_external_id", sa.BigInteger(), nullable=True),
        sa.Column("next_cycle_seq", sa.BigInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "open_run_watch_list",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("last_poll_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_poll_status", sa.Text(), nullable=True),
        sa.Column("last_poll_error", sa.Text(), nullable=True),
        sa.Column("last_reconciliation_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("collector_lock_held_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connector_health", sa.Text(), server_default=sa.text("'ok'"), nullable=False),
        sa.Column(
            "consecutive_poll_failures", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("last_successful_poll_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("pipeline_id", name="pk_sync_state"),
        sa.ForeignKeyConstraint(
            ["pipeline_id"], ["pipeline.id"], name="fk_sync_state_pipeline_id_pipeline"
        ),
        sa.CheckConstraint("connector_health IN ('ok', 'error')", name="connector_health"),
        sa.CheckConstraint(
            "last_poll_status IS NULL OR last_poll_status IN ('ok', 'error')",
            name="last_poll_status",
        ),
    )


def downgrade() -> None:
    op.drop_table("sync_state")
    op.drop_index(
        "ix_pipeline_run_source_result_source_id", table_name="pipeline_run_source_result"
    )
    op.drop_table("pipeline_run_source_result")
    op.drop_index("ix_pipeline_run_open", table_name="pipeline_run")
    op.drop_index("ix_pipeline_run_pipeline_id_external_id", table_name="pipeline_run")
    op.drop_index("ix_pipeline_run_pipeline_id_started_at", table_name="pipeline_run")
    op.drop_table("pipeline_run")
