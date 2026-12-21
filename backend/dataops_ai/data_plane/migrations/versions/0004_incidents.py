"""Phase 3: incident + incident_event with DB-enforced audit invariants (ADR 0011).

Revision ID: 0004
Revises: 0003

Triggers (see docs/PHASE3_CONTRACT.md section 3): append-only events, immutable incident
identity columns, never-deleted incidents, and a deferred constraint trigger requiring an
incident_event from the same transaction whenever lifecycle columns change.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TYPES = (
    "run_failed",
    "run_stuck",
    "run_partial_streak",
    "freshness_sla_breach",
    "schema_drift",
    "connector_unavailable",
)
STATES = (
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


def _ts(name: str, nullable: bool = False, default: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("now()") if default else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "incident",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("pipeline_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("triggering_pipeline_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("dedup_key", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("lifecycle_state", sa.Text(), nullable=False),
        sa.Column("acknowledged_by", postgresql.UUID(as_uuid=True), nullable=True),
        _ts("acknowledged_at", nullable=True),
        _ts("condition_cleared_at", nullable=True),
        _ts("detected_at"),
        _ts("resolved_at", nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_incident"),
        sa.UniqueConstraint(
            "pipeline_id", "type", "dedup_key", name="uq_incident_pipeline_id_type_dedup_key"
        ),
        sa.UniqueConstraint("id", "is_simulated", name="uq_incident_id_is_simulated"),
        sa.ForeignKeyConstraint(
            ["pipeline_id", "is_simulated"],
            ["pipeline.id", "pipeline.is_simulated"],
            name="fk_incident_pipeline_id_pipeline",
        ),
        sa.ForeignKeyConstraint(
            ["triggering_pipeline_run_id"],
            ["pipeline_run.id"],
            name="fk_incident_triggering_pipeline_run_id_pipeline_run",
        ),
        sa.ForeignKeyConstraint(
            ["acknowledged_by"],
            ["operator_account.id"],
            name="fk_incident_acknowledged_by_operator_account",
        ),
        sa.CheckConstraint(_in("type", TYPES), name="type"),
        sa.CheckConstraint(_in("severity", ("info", "warning", "critical")), name="severity"),
        sa.CheckConstraint(_in("status", ("open", "acknowledged", "resolved")), name="status"),
        sa.CheckConstraint(_in("lifecycle_state", STATES), name="lifecycle_state"),
        sa.CheckConstraint("dedup_key <> ''", name="dedup_key_nonempty"),
        sa.CheckConstraint(
            "status = CASE WHEN lifecycle_state IN ('resolved', 'closed_no_action') "
            "THEN 'resolved' WHEN acknowledged_at IS NOT NULL THEN 'acknowledged' "
            "ELSE 'open' END",
            name="status_consistent",
        ),
        sa.CheckConstraint("(resolved_at IS NOT NULL) = (status = 'resolved')", name="resolved_at"),
        sa.CheckConstraint(
            "(acknowledged_at IS NULL) = (acknowledged_by IS NULL)", name="acknowledged_pair"
        ),
    )
    op.create_index(
        "ix_incident_pipeline_id_detected_at", "incident", ["pipeline_id", "detected_at"]
    )
    op.create_index(
        "ux_incident_one_open_episode",
        "incident",
        ["pipeline_id", "type"],
        unique=True,
        postgresql_where=sa.text(
            "type IN ('freshness_sla_breach', 'run_partial_streak', 'connector_unavailable') "
            "AND lifecycle_state NOT IN ('resolved', 'closed_no_action') "
            "AND condition_cleared_at IS NULL"
        ),
    )

    op.create_table(
        "incident_event",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("incident_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("from_state", sa.Text(), nullable=True),
        sa.Column("to_state", sa.Text(), nullable=True),
        sa.Column(
            "detail", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column(
            "tx_id", sa.BigInteger(), server_default=sa.text("txid_current()"), nullable=False
        ),
        _ts("occurred_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_incident_event"),
        sa.UniqueConstraint("seq", name="uq_incident_event_seq"),
        sa.ForeignKeyConstraint(
            ["incident_id", "is_simulated"],
            ["incident.id", "incident.is_simulated"],
            name="fk_incident_event_incident_id_incident",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_in("event_type", EVENT_TYPES), name="event_type"),
        sa.CheckConstraint("actor ~ '^(system|ai_agent|human:[0-9a-f-]{36})$'", name="actor"),
        sa.CheckConstraint("from_state IS NULL OR " + _in("from_state", STATES), name="from_state"),
        sa.CheckConstraint("to_state IS NULL OR " + _in("to_state", STATES), name="to_state"),
    )
    op.create_index(
        "ix_incident_event_incident_id_occurred_at",
        "incident_event",
        ["incident_id", "occurred_at"],
    )

    op.execute(
        """
        CREATE FUNCTION incident_event_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'incident_event is append-only (% not allowed)', TG_OP
                USING ERRCODE = 'integrity_constraint_violation';
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_incident_event_append_only BEFORE UPDATE OR DELETE ON incident_event "
        "FOR EACH ROW EXECUTE FUNCTION incident_event_append_only()"
    )
    op.execute(
        """
        CREATE FUNCTION incident_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'incident rows are never deleted'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF NEW.pipeline_id IS DISTINCT FROM OLD.pipeline_id
               OR NEW.type IS DISTINCT FROM OLD.type
               OR NEW.dedup_key IS DISTINCT FROM OLD.dedup_key
               OR NEW.is_simulated IS DISTINCT FROM OLD.is_simulated
               OR NEW.detected_at IS DISTINCT FROM OLD.detected_at
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'incident identity columns are immutable'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_incident_guard BEFORE UPDATE OR DELETE ON incident "
        "FOR EACH ROW EXECUTE FUNCTION incident_guard()"
    )
    op.execute(
        """
        CREATE FUNCTION incident_require_event() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM incident_event e
                WHERE e.incident_id = NEW.id AND e.tx_id = txid_current()
            ) THEN
                RAISE EXCEPTION
                    'incident % changed state without an incident_event in the same transaction',
                    NEW.id USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NULL;
        END $$;
        """
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER trg_incident_require_event_ins AFTER INSERT ON incident "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION incident_require_event()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER trg_incident_require_event_upd AFTER UPDATE ON incident "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN ("
        "OLD.lifecycle_state IS DISTINCT FROM NEW.lifecycle_state "
        "OR OLD.status IS DISTINCT FROM NEW.status "
        "OR OLD.acknowledged_at IS DISTINCT FROM NEW.acknowledged_at "
        "OR OLD.condition_cleared_at IS DISTINCT FROM NEW.condition_cleared_at "
        "OR OLD.resolved_at IS DISTINCT FROM NEW.resolved_at) "
        "EXECUTE FUNCTION incident_require_event()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_incident_require_event_upd ON incident")
    op.execute("DROP TRIGGER trg_incident_require_event_ins ON incident")
    op.execute("DROP TRIGGER trg_incident_guard ON incident")
    op.execute("DROP TRIGGER trg_incident_event_append_only ON incident_event")
    op.execute("DROP FUNCTION incident_require_event()")
    op.execute("DROP FUNCTION incident_guard()")
    op.execute("DROP FUNCTION incident_event_append_only()")
    op.drop_index("ix_incident_event_incident_id_occurred_at", table_name="incident_event")
    op.drop_table("incident_event")
    op.drop_index("ux_incident_one_open_episode", table_name="incident")
    op.drop_index("ix_incident_pipeline_id_detected_at", table_name="incident")
    op.drop_table("incident")
