# ruff: noqa: E501
"""Phase 4: investigation, LLM usage ledger, model prices, LLM settings (ADR 0012).

Revision ID: 0007
Revises: 0006

DB-enforced guarantees (each has a raw-SQL test): trigger = 'manual' only; composite FK pinning
``is_simulated`` to the incident; one active (pending|running) investigation per incident; one
completed investigation per cache key; the citation guard trigger; llm_usage is never deleted and
only moves forward; llm_setting is a single row. Money columns are numeric(12,6) >= 0.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

STATUSES = ("pending", "running", "completed", "failed")
OUTCOMES = ("hypotheses", "insufficient_evidence", "degraded")
PURPOSES = ("investigation", "embedding_index", "embedding_query", "eval")
USAGE_STATUSES = ("reserved", "settled", "uncertain", "released")
PROVIDERS = ("offline", "openai")


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _ts(name: str, nullable: bool = False, default: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("now()") if default else None,
        nullable=nullable,
    )


def _money(name: str, nullable: bool = False, default: str | None = None) -> sa.Column:
    return sa.Column(
        name,
        sa.Numeric(12, 6),
        server_default=sa.text(default) if default is not None else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "investigation",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("incident_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("pipeline_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("trigger", sa.Text(), server_default=sa.text("'manual'"), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("requested_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Text(), nullable=False),
        sa.Column("corpus_version", sa.Text(), nullable=False),
        sa.Column("evidence_snapshot_hash", sa.Text(), nullable=False),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column(
            "evidence", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column(
            "retrieved", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("citation_validation", postgresql.JSONB(), nullable=True),
        sa.Column("confidence_level", sa.Text(), nullable=True),
        sa.Column("uncertainty_reason", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("provider_calls", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _ts("lease_expires_at", nullable=True),
        _ts("heartbeat_at", nullable=True),
        _ts("started_at", nullable=True),
        _ts("completed_at", nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_investigation"),
        sa.ForeignKeyConstraint(
            ["incident_id", "is_simulated"],
            ["incident.id", "incident.is_simulated"],
            name="fk_investigation_incident_id_incident",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["operator_account.id"],
            name="fk_investigation_requested_by_operator_account",
        ),
        sa.CheckConstraint("trigger = 'manual'", name="trigger_manual_only"),
        sa.CheckConstraint(_in("status", STATUSES), name="status"),
        sa.CheckConstraint("outcome IS NULL OR " + _in("outcome", OUTCOMES), name="outcome"),
        sa.CheckConstraint(
            "(outcome IS NOT NULL) = (status = 'completed')", name="outcome_iff_completed"
        ),
        sa.CheckConstraint(_in("provider", PROVIDERS), name="provider"),
        sa.CheckConstraint(
            "confidence_level IS NULL OR " + _in("confidence_level", ("low", "medium", "high")),
            name="confidence_level",
        ),
        sa.CheckConstraint(
            "status <> 'failed' OR error_code IS NOT NULL", name="failed_has_error_code"
        ),
        sa.CheckConstraint("attempt_count >= 0 AND provider_calls >= 0", name="counts_nonnegative"),
        sa.CheckConstraint(
            "cache_key <> '' AND evidence_snapshot_hash <> ''", name="keys_nonempty"
        ),
    )
    op.create_index(
        "ix_investigation_incident_id_created_at", "investigation", ["incident_id", "created_at"]
    )
    op.create_index(
        "ux_investigation_one_active_per_incident",
        "investigation",
        ["incident_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
    op.create_index(
        "ux_investigation_one_completed_per_cache_key",
        "investigation",
        ["cache_key"],
        unique=True,
        postgresql_where=sa.text(
            "status = 'completed' AND outcome IN ('hypotheses', 'insufficient_evidence')"
        ),
    )

    op.execute(
        """
        CREATE FUNCTION investigation_citation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            hyp jsonb;
            cited text;
            hyps jsonb;
            ids jsonb;
        BEGIN
            IF NEW.outcome = 'hypotheses' THEN
                hyps := NEW.result -> 'root_cause_hypotheses';
                IF hyps IS NULL OR jsonb_typeof(hyps) <> 'array' OR jsonb_array_length(hyps) < 1 THEN
                    RAISE EXCEPTION 'investigation with outcome=hypotheses needs >= 1 hypothesis'
                        USING ERRCODE = 'integrity_constraint_violation';
                END IF;
                IF jsonb_typeof(NEW.evidence) <> 'array' THEN
                    RAISE EXCEPTION 'investigation evidence must be a json array'
                        USING ERRCODE = 'integrity_constraint_violation';
                END IF;
                FOR hyp IN SELECT jsonb_array_elements(hyps) LOOP
                    ids := hyp -> 'supporting_evidence_ids';
                    IF ids IS NULL OR jsonb_typeof(ids) <> 'array' OR jsonb_array_length(ids) < 1 THEN
                        RAISE EXCEPTION 'every hypothesis needs a non-empty supporting_evidence_ids'
                            USING ERRCODE = 'integrity_constraint_violation';
                    END IF;
                    FOR cited IN SELECT jsonb_array_elements_text(ids) LOOP
                        IF cited = '' OR NOT EXISTS (
                            SELECT 1 FROM jsonb_array_elements(NEW.evidence) e
                            WHERE e ->> 'id' = cited
                        ) THEN
                            RAISE EXCEPTION 'hypothesis cites unknown evidence id %', cited
                                USING ERRCODE = 'integrity_constraint_violation';
                        END IF;
                    END LOOP;
                END LOOP;
            ELSIF NEW.outcome = 'insufficient_evidence' THEN
                hyps := NEW.result -> 'root_cause_hypotheses';
                IF hyps IS NOT NULL AND (jsonb_typeof(hyps) <> 'array' OR jsonb_array_length(hyps) > 0) THEN
                    RAISE EXCEPTION 'insufficient_evidence must carry no hypotheses'
                        USING ERRCODE = 'integrity_constraint_violation';
                END IF;
                IF NEW.provider_calls <> 0 THEN
                    RAISE EXCEPTION 'insufficient_evidence must make no provider call'
                        USING ERRCODE = 'integrity_constraint_violation';
                END IF;
            END IF;
            RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER investigation_citation_guard BEFORE INSERT OR UPDATE ON investigation "
        "FOR EACH ROW EXECUTE FUNCTION investigation_citation_guard()"
    )

    op.create_table(
        "llm_usage",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("investigation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'reserved'"), nullable=False),
        _money("reserved_usd", default="0"),
        _money("actual_usd", nullable=True),
        sa.Column("overrun", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "price_snapshot",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        _ts("created_at", default=True),
        _ts("settled_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_llm_usage"),
        sa.ForeignKeyConstraint(
            ["investigation_id"],
            ["investigation.id"],
            name="fk_llm_usage_investigation_id_investigation",
        ),
        sa.CheckConstraint(_in("purpose", PURPOSES), name="purpose"),
        sa.CheckConstraint(_in("kind", ("chat", "embedding")), name="kind"),
        sa.CheckConstraint(_in("provider", PROVIDERS), name="provider"),
        sa.CheckConstraint(_in("status", USAGE_STATUSES), name="status"),
        sa.CheckConstraint(
            "status <> 'settled' OR actual_usd IS NOT NULL", name="settled_has_actual"
        ),
        sa.CheckConstraint(
            "reserved_usd >= 0 AND (actual_usd IS NULL OR actual_usd >= 0)",
            name="money_nonnegative",
        ),
        sa.CheckConstraint(
            "coalesce(input_tokens, 0) >= 0 AND coalesce(cached_input_tokens, 0) >= 0 "
            "AND coalesce(output_tokens, 0) >= 0 AND coalesce(reasoning_tokens, 0) >= 0",
            name="tokens_nonnegative",
        ),
    )
    op.create_index("ix_llm_usage_created_at", "llm_usage", ["created_at"])
    op.execute(
        """
        CREATE FUNCTION llm_usage_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'llm_usage rows are never deleted'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.purpose IS DISTINCT FROM OLD.purpose
               OR NEW.kind IS DISTINCT FROM OLD.kind
               OR NEW.provider IS DISTINCT FROM OLD.provider
               OR NEW.model IS DISTINCT FROM OLD.model
               OR NEW.reserved_usd IS DISTINCT FROM OLD.reserved_usd
               OR NEW.investigation_id IS DISTINCT FROM OLD.investigation_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'llm_usage identity and reservation columns are immutable'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
                (OLD.status = 'reserved' AND NEW.status IN ('settled', 'uncertain', 'released'))
                OR (OLD.status = 'uncertain' AND NEW.status IN ('settled', 'released'))
            ) THEN
                RAISE EXCEPTION 'llm_usage status cannot move % -> %', OLD.status, NEW.status
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF OLD.status IN ('settled', 'released') AND (
                NEW.actual_usd IS DISTINCT FROM OLD.actual_usd
                OR NEW.input_tokens IS DISTINCT FROM OLD.input_tokens
                OR NEW.output_tokens IS DISTINCT FROM OLD.output_tokens) THEN
                RAISE EXCEPTION 'a settled/released llm_usage row is final'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_llm_usage_guard BEFORE UPDATE OR DELETE ON llm_usage "
        "FOR EACH ROW EXECUTE FUNCTION llm_usage_guard()"
    )

    op.create_table(
        "llm_model_price",
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        _money("input_per_mtok"),
        _money("cached_input_per_mtok", nullable=True),
        _money("output_per_mtok", nullable=True),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        _ts("updated_at", default=True),
        sa.PrimaryKeyConstraint("model", name="pk_llm_model_price"),
        sa.CheckConstraint(_in("kind", ("chat", "embedding")), name="kind"),
        sa.CheckConstraint(
            "input_per_mtok >= 0 AND coalesce(cached_input_per_mtok, 0) >= 0 "
            "AND coalesce(output_per_mtok, 0) >= 0",
            name="nonnegative",
        ),
    )

    op.create_table(
        "llm_setting",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        _money("daily_budget_usd", default="0"),
        _money("monthly_budget_usd", default="0"),
        _money("eval_budget_usd", default="0"),
        sa.Column("max_concurrent", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "max_starts_per_minute", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("max_starts_per_hour", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "max_per_incident_per_hour", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        _ts("updated_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_llm_setting"),
        sa.CheckConstraint("id = 1", name="singleton"),
        sa.CheckConstraint(
            "daily_budget_usd >= 0 AND monthly_budget_usd >= 0 AND eval_budget_usd >= 0 "
            "AND max_concurrent >= 0 AND max_starts_per_minute >= 0 "
            "AND max_starts_per_hour >= 0 AND max_per_incident_per_hour >= 0",
            name="nonnegative",
        ),
    )
    op.execute("INSERT INTO llm_setting (id) VALUES (1)")


def downgrade() -> None:
    op.drop_table("llm_setting")
    op.drop_table("llm_model_price")
    op.execute("DROP TRIGGER trg_llm_usage_guard ON llm_usage")
    op.drop_table("llm_usage")
    op.execute("DROP FUNCTION llm_usage_guard()")
    op.execute("DROP TRIGGER investigation_citation_guard ON investigation")
    op.drop_table("investigation")
    op.execute("DROP FUNCTION investigation_citation_guard()")
