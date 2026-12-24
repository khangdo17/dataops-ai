# ruff: noqa: E501
"""Phase 4.1: resumable evaluation runs (``eval_run`` + ``eval_run_item``).

Revision ID: 0008
Revises: 0007

A live (or rehearsal) evaluation is a plan of idempotent items. ``unique (run_id, item_key)`` makes a
resumed run unable to create a second row for the same request; an item that is ``sending`` when a
process dies can never be re-sent automatically (it becomes ``uncertain`` and stays charged in the
ledger). Results are append-only per item once ``done``.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

RUN_STATUSES = ("planned", "running", "paused", "completed", "stopped", "failed")
ITEM_STATUSES = ("pending", "sending", "done", "failed", "uncertain", "skipped")


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        server_default=sa.text("gen_random_uuid()"),
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "eval_run",
        _uuid_pk(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'planned'"), nullable=False),
        sa.Column("stop_reason", sa.Text(), nullable=True),
        sa.Column("plan_hash", sa.Text(), nullable=False),
        sa.Column(
            "config", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("max_requests", sa.Integer(), nullable=False),
        sa.Column("max_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("resume_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.Text(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_run"),
        sa.UniqueConstraint("name", name="uq_eval_run_name"),
        sa.CheckConstraint(_in("status", RUN_STATUSES), name="status"),
        sa.CheckConstraint(_in("kind", ("live", "rehearsal")), name="kind"),
        sa.CheckConstraint("max_requests > 0 AND max_usd >= 0", name="limits_positive"),
    )
    op.create_table(
        "eval_run_item",
        _uuid_pk(),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("item_key", sa.Text(), nullable=False),
        sa.Column("phase", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("usage_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "payload", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_run_item"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["eval_run.id"], name="fk_eval_run_item_run_id_eval_run"
        ),
        sa.ForeignKeyConstraint(
            ["usage_id"], ["llm_usage.id"], name="fk_eval_run_item_usage_id_llm_usage"
        ),
        sa.UniqueConstraint("run_id", "item_key", name="uq_eval_run_item_run_id_item_key"),
        sa.CheckConstraint(_in("status", ITEM_STATUSES), name="status"),
        sa.CheckConstraint("status <> 'done' OR result IS NOT NULL", name="done_has_result"),
        sa.CheckConstraint("attempts >= 0", name="attempts_nonnegative"),
    )
    op.create_index("ix_eval_run_item_run_id_position", "eval_run_item", ["run_id", "position"])
    op.execute(
        """
        CREATE FUNCTION eval_run_item_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'eval_run_item rows are never deleted'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF OLD.status = 'done' AND (NEW.status <> 'done' OR NEW.result IS DISTINCT FROM OLD.result
                                        OR NEW.item_key IS DISTINCT FROM OLD.item_key) THEN
                RAISE EXCEPTION 'a done eval item is immutable'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER trg_eval_run_item_guard BEFORE UPDATE OR DELETE ON eval_run_item "
        "FOR EACH ROW EXECUTE FUNCTION eval_run_item_guard()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_eval_run_item_guard ON eval_run_item")
    op.drop_table("eval_run_item")
    op.drop_table("eval_run")
    op.execute("DROP FUNCTION eval_run_item_guard()")
