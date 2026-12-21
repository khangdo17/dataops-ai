"""Phase 3: detection configuration (per-pipeline connector threshold, rule + global settings).

Revision ID: 0005
Revises: 0004

Owner-approved defaults (ADR 0011): severities critical ("high") except run_partial_streak
warning ("medium"); only run_stuck may auto-resolve (DB CHECK).
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

RULES = (
    "run_failed",
    "run_stuck",
    "run_partial_streak",
    "freshness_sla_breach",
    "schema_drift",
    "connector_unavailable",
)


def upgrade() -> None:
    op.add_column(
        "pipeline",
        sa.Column(
            "connector_unavailable_threshold",
            sa.Integer(),
            server_default=sa.text("3"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "connector_unavailable_threshold", "pipeline", "connector_unavailable_threshold >= 1"
    )
    op.create_check_constraint("partial_streak_min", "pipeline", "partial_streak_threshold >= 2")

    op.create_table(
        "detection_rule_config",
        sa.Column("rule_type", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "auto_resolve_on_clear", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("rule_type", name="pk_detection_rule_config"),
        sa.CheckConstraint(
            "rule_type IN (" + ", ".join(f"'{r}'" for r in RULES) + ")", name="rule_type"
        ),
        sa.CheckConstraint("severity IN ('info', 'warning', 'critical')", name="severity"),
        sa.CheckConstraint(
            "NOT auto_resolve_on_clear OR rule_type = 'run_stuck'",
            name="auto_resolve_run_stuck_only",
        ),
    )
    op.create_table(
        "detection_setting",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column(
            "max_poll_age_seconds", sa.Integer(), server_default=sa.text("5400"), nullable=False
        ),
        sa.Column(
            "run_age_limit_seconds", sa.Integer(), server_default=sa.text("86400"), nullable=False
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_detection_setting"),
        sa.CheckConstraint("id = 1", name="singleton"),
        sa.CheckConstraint(
            "max_poll_age_seconds > 0 AND run_age_limit_seconds > 0", name="positive"
        ),
    )
    op.execute(
        "INSERT INTO detection_rule_config (rule_type, severity, enabled, auto_resolve_on_clear) "
        "VALUES ('run_failed','critical',true,false), ('run_stuck','critical',true,true), "
        "('run_partial_streak','warning',true,false), "
        "('freshness_sla_breach','critical',true,false), ('schema_drift','critical',true,false), "
        "('connector_unavailable','critical',true,false)"
    )
    op.execute("INSERT INTO detection_setting (id) VALUES (1)")


def downgrade() -> None:
    op.drop_table("detection_setting")
    op.drop_table("detection_rule_config")
    op.drop_constraint("partial_streak_min", "pipeline", type_="check")
    op.drop_constraint("connector_unavailable_threshold", "pipeline", type_="check")
    op.drop_column("pipeline", "connector_unavailable_threshold")
