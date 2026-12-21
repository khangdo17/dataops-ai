"""Negative tests for tools/drift/check_drift.py: the checker must FAIL on injected schema drift.

Needs PostgreSQL (DATABASE_URL) and the backend environment (run via
`uv run --project backend pytest tests/ci`). Each case migrates a throwaway schema, applies one
mutation, and asserts the expected mismatch. REQUIRE_DB_TESTS=1 turns a missing DB into a failure.
"""
import os
import sys
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools" / "drift"))
sys.path.insert(0, str(REPO / "backend"))

sqlalchemy = pytest.importorskip("sqlalchemy")
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

BASE = os.environ.get("DATABASE_URL")
if not BASE:
    if os.environ.get("REQUIRE_DB_TESTS") == "1":
        pytest.fail("DATABASE_URL not set (REQUIRE_DB_TESTS=1)", pytrace=False)
    pytest.skip("DATABASE_URL not set; drift negative tests need PostgreSQL", allow_module_level=True)

import check_drift  # noqa: E402
from alembic import command  # noqa: E402
from dataops_ai.data_plane.migration_runner import alembic_config  # noqa: E402


@pytest.fixture
def schema_url(monkeypatch):
    name = f"drift_{uuid.uuid4().hex[:10]}"
    admin = create_engine(BASE, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE SCHEMA "{name}"'))
    url = (
        make_url(BASE)
        .update_query_dict({"options": f"-csearch_path={name}"})
        .render_as_string(hide_password=False)
    )
    command.upgrade(alembic_config(url), "head")
    monkeypatch.setenv("DATABASE_URL", url)
    yield url
    with admin.connect() as c:
        c.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))
    admin.dispose()


def _mutate(url: str, *statements: str) -> None:
    eng = create_engine(url)
    with eng.begin() as conn:
        for s in statements:
            conn.execute(text(s))
    eng.dispose()


def test_baseline_has_no_drift(schema_url):
    assert check_drift.check_schema() == []


CASES = {
    "extra column": (
        ["alter table operator_account add column rogue text"],
        "operator_account.rogue exists in migrations but is not documented",
    ),
    "missing column": (
        ["alter table operator_account drop column recovery_execute_scope"],
        "operator_account.recovery_execute_scope is documented but missing",
    ),
    "nullability": (
        ["alter table operator_account alter column email drop not null"],
        "operator_account.email nullable=True, documented False",
    ),
    "type boolean->integer": (
        [
            "alter table operator_account alter column is_active drop default",
            "alter table operator_account alter column is_active type integer using is_active::int",
        ],
        "operator_account.is_active type is integer, documented boolean",
    ),
    "type uuid->text": (
        [
            "alter table refresh_token drop constraint fk_refresh_token_rotated_from_id_refresh_token",
            "alter table refresh_token alter column rotated_from_id type text using rotated_from_id::text",
        ],
        "refresh_token.rotated_from_id type is text, documented uuid",
    ),
    "undocumented table": (["create table rogue_table(id int)"], "table 'rogue_table' exists"),
    "dropped unique index": (
        ["drop index ux_refresh_token_token_hash"],
        "refresh_token missing documented unique constraint/index on ['token_hash']",
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_schema_drift_is_detected(schema_url, name):
    statements, expected = CASES[name]
    _mutate(schema_url, *statements)
    errors = check_drift.check_schema()
    assert any(expected in e for e in errors), errors
