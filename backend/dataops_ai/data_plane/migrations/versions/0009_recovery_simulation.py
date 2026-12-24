"""Phase 5: recovery_action, recovery_audit_event, simulation_run (ADR 0013).

The human-approval gate, the legal status transitions, the executor stamp, the simulation
pins and the append-only audit trail are all enforced by the database, not only by code.

Revision ID: 0009
Revises: 0008
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_UUID_PK = "id uuid DEFAULT gen_random_uuid() NOT NULL"

STATEMENTS = (
    "ALTER TABLE pipeline_run ADD COLUMN manually_closed_at timestamptz",
    f"""
    CREATE TABLE recovery_action (
        {_UUID_PK},
        incident_id uuid NOT NULL,
        pipeline_id uuid NOT NULL,
        is_simulated boolean NOT NULL,
        action_type text NOT NULL,
        executor text NOT NULL,
        status text NOT NULL,
        proposed_by text NOT NULL,
        source_investigation_id uuid,
        target_run_id uuid,
        affected_source_keys text[] DEFAULT '{{}}'::text[] NOT NULL,
        params jsonb DEFAULT '{{}}'::jsonb NOT NULL,
        deep_link text,
        copyable_command text,
        rationale text NOT NULL,
        proposed_at timestamptz NOT NULL,
        approved_at timestamptz,
        approved_by uuid,
        rejected_at timestamptz,
        rejected_by uuid,
        rejection_reason text,
        executed_at timestamptz,
        executed_by uuid,
        execution_attestation text,
        validated_at timestamptz,
        validation_result text,
        validation_detail jsonb,
        created_at timestamptz DEFAULT now() NOT NULL,
        CONSTRAINT pk_recovery_action PRIMARY KEY (id),
        CONSTRAINT uq_recovery_action_id_is_simulated UNIQUE (id, is_simulated),
        CONSTRAINT fk_recovery_action_pipeline_id_pipeline FOREIGN KEY (pipeline_id, is_simulated)
            REFERENCES pipeline (id, is_simulated),
        CONSTRAINT fk_recovery_action_incident_id_incident FOREIGN KEY (incident_id, is_simulated)
            REFERENCES incident (id, is_simulated),
        CONSTRAINT fk_recovery_action_source_investigation_id_investigation
            FOREIGN KEY (source_investigation_id) REFERENCES investigation (id),
        CONSTRAINT fk_recovery_action_target_run_id_pipeline_run FOREIGN KEY (target_run_id)
            REFERENCES pipeline_run (id),
        CONSTRAINT fk_recovery_action_approved_by_operator_account FOREIGN KEY (approved_by)
            REFERENCES operator_account (id),
        CONSTRAINT fk_recovery_action_rejected_by_operator_account FOREIGN KEY (rejected_by)
            REFERENCES operator_account (id),
        CONSTRAINT fk_recovery_action_executed_by_operator_account FOREIGN KEY (executed_by)
            REFERENCES operator_account (id),
        CONSTRAINT ck_recovery_action_action_type CHECK (action_type IN
            ('advisory_retry', 'force_finalize_stuck_run', 'acknowledge_and_monitor')),
        CONSTRAINT ck_recovery_action_status CHECK (status IN
            ('proposed', 'approved', 'rejected', 'executing', 'validated', 'failed')),
        CONSTRAINT ck_recovery_action_simulated_executor CHECK
            (is_simulated = (executor = 'mock_action')),
        CONSTRAINT ck_recovery_action_human_approval CHECK
            (status IN ('proposed', 'rejected')
             OR (approved_at IS NOT NULL AND approved_by IS NOT NULL)),
        CONSTRAINT ck_recovery_action_human_execution CHECK
            (status IN ('proposed', 'approved', 'rejected')
             OR (executed_at IS NOT NULL AND executed_by IS NOT NULL)),
        CONSTRAINT ck_recovery_action_validation_result CHECK (validation_result IS NULL OR
            validation_result IN ('pending', 'original_source_recovered',
            'original_source_still_failing', 'no_subsequent_run_observed',
            'freshness_recovered', 'still_stale', 'condition_cleared', 'condition_persists',
            'not_applicable'))
    )
    """,
    "CREATE INDEX ix_recovery_action_incident_id ON recovery_action (incident_id)",
    "CREATE INDEX ix_recovery_action_status ON recovery_action (status)",
    "CREATE INDEX ix_recovery_action_pipeline_id_created_at "
    "ON recovery_action (pipeline_id, created_at)",
    "CREATE UNIQUE INDEX ux_recovery_action_one_active_per_incident ON recovery_action "
    "(incident_id) WHERE status IN ('proposed', 'approved', 'executing')",
    f"""
    CREATE TABLE recovery_audit_event (
        {_UUID_PK},
        seq bigint GENERATED ALWAYS AS IDENTITY,
        recovery_action_id uuid NOT NULL,
        pipeline_id uuid NOT NULL,
        is_simulated boolean NOT NULL,
        from_status text,
        to_status text NOT NULL,
        actor text NOT NULL,
        detail jsonb DEFAULT '{{}}'::jsonb NOT NULL,
        tx_id bigint DEFAULT txid_current() NOT NULL,
        occurred_at timestamptz NOT NULL,
        CONSTRAINT pk_recovery_audit_event PRIMARY KEY (id),
        CONSTRAINT uq_recovery_audit_event_seq UNIQUE (seq),
        CONSTRAINT fk_recovery_audit_event_recovery_action_id_recovery_action
            FOREIGN KEY (recovery_action_id, is_simulated)
            REFERENCES recovery_action (id, is_simulated),
        CONSTRAINT fk_recovery_audit_event_pipeline_id_pipeline
            FOREIGN KEY (pipeline_id, is_simulated) REFERENCES pipeline (id, is_simulated),
        CONSTRAINT ck_recovery_audit_event_actor CHECK
            (actor ~ '^(system|human:[0-9a-f-]{{36}})$')
    )
    """,
    "CREATE INDEX ix_recovery_audit_event_recovery_action_id_occurred_at "
    "ON recovery_audit_event (recovery_action_id, occurred_at)",
    f"""
    CREATE TABLE simulation_run (
        {_UUID_PK},
        scenario_key text NOT NULL,
        pipeline_id uuid NOT NULL,
        pipeline_is_simulated boolean NOT NULL,
        status text NOT NULL,
        started_by uuid NOT NULL,
        started_at timestamptz NOT NULL,
        resulting_incident_id uuid,
        cleaned_up_at timestamptz,
        CONSTRAINT pk_simulation_run PRIMARY KEY (id),
        CONSTRAINT fk_simulation_run_pipeline_id_pipeline
            FOREIGN KEY (pipeline_id, pipeline_is_simulated)
            REFERENCES pipeline (id, is_simulated),
        CONSTRAINT fk_simulation_run_started_by_operator_account FOREIGN KEY (started_by)
            REFERENCES operator_account (id),
        CONSTRAINT fk_simulation_run_resulting_incident_id_incident
            FOREIGN KEY (resulting_incident_id) REFERENCES incident (id),
        CONSTRAINT ck_simulation_run_simulated_only CHECK (pipeline_is_simulated = true),
        CONSTRAINT ck_simulation_run_status CHECK (status IN ('completed', 'cleaned_up'))
    )
    """,
    """
    CREATE FUNCTION recovery_action_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'recovery_action rows are never deleted'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF TG_OP = 'INSERT' THEN
            IF NEW.status <> 'proposed' THEN
                RAISE EXCEPTION 'a recovery action starts as proposed'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            NEW.executor := CASE
                WHEN NEW.is_simulated THEN 'mock_action'
                WHEN NEW.action_type = 'advisory_retry' THEN 'human_attestation'
                WHEN NEW.action_type = 'force_finalize_stuck_run' THEN 'force_finalize'
                ELSE 'none' END;
            RETURN NEW;
        END IF;
        IF NEW.incident_id IS DISTINCT FROM OLD.incident_id
           OR NEW.pipeline_id IS DISTINCT FROM OLD.pipeline_id
           OR NEW.is_simulated IS DISTINCT FROM OLD.is_simulated
           OR NEW.action_type IS DISTINCT FROM OLD.action_type
           OR NEW.executor IS DISTINCT FROM OLD.executor
           OR NEW.target_run_id IS DISTINCT FROM OLD.target_run_id
           OR NEW.affected_source_keys IS DISTINCT FROM OLD.affected_source_keys THEN
            RAISE EXCEPTION 'recovery_action identity and target columns are immutable'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
            (OLD.status = 'proposed' AND NEW.status IN ('approved', 'rejected'))
            OR (OLD.status = 'approved' AND NEW.status IN ('executing', 'rejected'))
            OR (OLD.status = 'executing' AND NEW.status IN ('validated', 'failed'))
        ) THEN
            RAISE EXCEPTION 'illegal recovery transition % -> %', OLD.status, NEW.status
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END $$
    """,
    "CREATE TRIGGER trg_recovery_action_guard BEFORE INSERT OR UPDATE OR DELETE "
    "ON recovery_action FOR EACH ROW EXECUTE FUNCTION recovery_action_guard()",
    """
    CREATE FUNCTION recovery_audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'recovery_audit_event is append-only (% not allowed)', TG_OP
            USING ERRCODE = 'integrity_constraint_violation';
    END $$
    """,
    "CREATE TRIGGER trg_recovery_audit_append_only BEFORE UPDATE OR DELETE "
    "ON recovery_audit_event FOR EACH ROW EXECUTE FUNCTION recovery_audit_append_only()",
    """
    CREATE FUNCTION recovery_require_audit() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'UPDATE' AND NEW.status IS NOT DISTINCT FROM OLD.status THEN
            RETURN NULL;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM recovery_audit_event e
            WHERE e.recovery_action_id = NEW.id AND e.tx_id = txid_current()
              AND e.to_status = NEW.status
        ) THEN
            RAISE EXCEPTION 'recovery_action % changed status without an audit event', NEW.id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NULL;
    END $$
    """,
    "CREATE CONSTRAINT TRIGGER trg_recovery_require_audit AFTER INSERT OR UPDATE "
    "ON recovery_action DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
    "EXECUTE FUNCTION recovery_require_audit()",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE simulation_run")
    op.execute("DROP TABLE recovery_audit_event")
    op.execute("DROP TABLE recovery_action")
    op.execute("DROP FUNCTION recovery_require_audit()")
    op.execute("DROP FUNCTION recovery_audit_append_only()")
    op.execute("DROP FUNCTION recovery_action_guard()")
    op.execute("ALTER TABLE pipeline_run DROP COLUMN manually_closed_at")
