"""Phase 1: operator_account and refresh_token only (docs/DATA_MODEL.md section 2).

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operator_account",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column(
            "recovery_execute_scope", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
        sa.CheckConstraint(
            "role IN ('viewer', 'operator', 'admin')", name="ck_operator_account_role"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_operator_account"),
    )
    op.create_index("ux_operator_account_email", "operator_account", ["email"], unique=True)

    op.create_table(
        "refresh_token",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("operator_account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column(
            "issued_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotated_from_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_from_ip", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["operator_account_id"],
            ["operator_account.id"],
            name="fk_refresh_token_operator_account_id_operator_account",
        ),
        sa.ForeignKeyConstraint(
            ["rotated_from_id"],
            ["refresh_token.id"],
            name="fk_refresh_token_rotated_from_id_refresh_token",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_refresh_token"),
    )
    op.create_index(
        "ix_refresh_token_operator_account_id", "refresh_token", ["operator_account_id"]
    )
    op.create_index("ux_refresh_token_token_hash", "refresh_token", ["token_hash"], unique=True)


def downgrade() -> None:
    op.drop_index("ux_refresh_token_token_hash", table_name="refresh_token")
    op.drop_index("ix_refresh_token_operator_account_id", table_name="refresh_token")
    op.drop_table("refresh_token")
    op.drop_index("ux_operator_account_email", table_name="operator_account")
    op.drop_table("operator_account")
