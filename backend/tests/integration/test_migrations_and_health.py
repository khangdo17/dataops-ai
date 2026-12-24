import json
from pathlib import Path

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from dataops_ai.api.app import create_app
from dataops_ai.data_plane.migration_runner import alembic_config, head_revision
from tests.integration.conftest import make_settings

PHASE1_TABLES = {"operator_account", "refresh_token"}
PHASE2_TABLES = {
    "pipeline",
    "source",
    "pipeline_connector_credential",
    "pipeline_run",
    "pipeline_run_source_result",
    "sync_state",
}
PHASE3_TABLES = {"incident", "incident_event", "detection_rule_config", "detection_setting"}
PHASE4_TABLES = {
    "knowledge_base_document",
    "knowledge_base_chunk",
    "incident_resolution_summary",
    "investigation",
    "eval_run",
    "eval_run_item",
    "llm_usage",
    "llm_model_price",
    "llm_setting",
}
PHASE5_TABLES = {"recovery_action", "recovery_audit_event", "simulation_run"}
MIGRATED_TABLES = (
    PHASE1_TABLES | PHASE2_TABLES | PHASE3_TABLES | PHASE4_TABLES | PHASE5_TABLES
)  # extend per phase; no speculative tables


def _tables(engine):
    return set(inspect(engine).get_table_names())


def test_migration_up_down_creates_only_migrated_phase_tables(schema_factory):
    url = schema_factory()
    cfg = alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(cfg, "head")
        assert _tables(engine) == MIGRATED_TABLES | {"alembic_version"}
        insp = inspect(engine)
        ix = {i["name"]: i for i in insp.get_indexes("refresh_token")}
        assert ix["ux_refresh_token_token_hash"]["unique"]
        assert ix["ix_refresh_token_operator_account_id"]["column_names"] == ["operator_account_id"]
        email_ix = {i["name"]: i for i in insp.get_indexes("operator_account")}
        assert email_ix["ux_operator_account_email"]["unique"]
        cols = {c["name"]: c for c in insp.get_columns("operator_account")}
        assert set(cols) == {
            "id",
            "email",
            "password_hash",
            "role",
            "recovery_execute_scope",
            "is_active",
            "created_at",
            "updated_at",
        }
        assert {c["name"] for c in insp.get_columns("refresh_token")} == {
            "id",
            "operator_account_id",
            "token_hash",
            "issued_at",
            "expires_at",
            "revoked_at",
            "rotated_from_id",
            "created_from_ip",
        }
        command.downgrade(cfg, "base")
        assert _tables(engine) == {"alembic_version"}
        command.upgrade(cfg, "head")
        assert _tables(engine) == MIGRATED_TABLES | {"alembic_version"}
    finally:
        engine.dispose()


def test_vector_extension_installed_by_phase4_migration(migrated_url):
    engine = create_engine(migrated_url)
    with engine.connect() as c:  # pgvector arrives with 0006 (Phase 4), not before
        assert (
            c.execute(text("SELECT count(*) FROM pg_extension WHERE extname='vector'")).scalar()
            == 1
        )
    engine.dispose()


def test_db_constraints(migrated_url):
    engine = create_engine(migrated_url)
    ins = "INSERT INTO operator_account (email, password_hash, role) VALUES (:e, 'h', :r)"
    try:
        with engine.begin() as c:
            c.execute(text("TRUNCATE refresh_token, operator_account CASCADE"))
            c.execute(text(ins), {"e": "a@x.co", "r": "viewer"})
        with pytest.raises(IntegrityError), engine.begin() as c:
            c.execute(text(ins), {"e": "b@x.co", "r": "root"})
        with pytest.raises(IntegrityError), engine.begin() as c:
            c.execute(text(ins), {"e": "a@x.co", "r": "admin"})
        with engine.begin() as c:
            acct = c.execute(
                text("SELECT id, recovery_execute_scope, is_active FROM operator_account")
            ).one()
            assert acct.recovery_execute_scope is False and acct.is_active is True
            rt = (
                "INSERT INTO refresh_token (operator_account_id, token_hash, expires_at) "
                "VALUES (:a, :h, now())"
            )
            c.execute(text(rt), {"a": acct.id, "h": "dup"})
        with pytest.raises(IntegrityError), engine.begin() as c:
            c.execute(text(rt), {"a": acct.id, "h": "dup"})
    finally:
        with engine.begin() as c:
            c.execute(text("TRUNCATE refresh_token, operator_account CASCADE"))
        engine.dispose()


def test_head_revision_matches_migration_file():
    assert head_revision() == "0009"


def test_readyz_ok(client):
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "checks": {"database": "ok", "migrations": "ok"}}


def test_readyz_fails_when_not_migrated(schema_factory):
    url = schema_factory()  # empty schema: reachable but no alembic_version
    app = create_app(make_settings(url))
    try:
        with TestClient(app) as c:
            r = c.get("/readyz")
            assert r.status_code == 503
            assert r.json()["checks"] == {"database": "ok", "migrations": "fail"}
            assert c.get("/healthz").status_code == 200
    finally:
        app.state.engine.dispose()


def test_readyz_fails_on_stale_revision(schema_factory):
    url = schema_factory()
    command.upgrade(alembic_config(url), "head")
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("UPDATE alembic_version SET version_num = '0000'"))
    engine.dispose()
    app = create_app(make_settings(url))
    try:
        with TestClient(app) as c:
            r = c.get("/readyz")
            assert r.status_code == 503 and r.json()["checks"]["migrations"] == "fail"
    finally:
        app.state.engine.dispose()


def test_readyz_fails_when_db_down_without_leaking_details():
    app = create_app(make_settings("postgresql+psycopg://leaky_user:leaky_pw@127.0.0.1:1/nodb"))
    try:
        with TestClient(app) as c:
            r = c.get("/readyz")
            assert r.status_code == 503
            assert r.json() == {
                "status": "not_ready",
                "checks": {"database": "fail", "migrations": "fail"},
            }
            assert "leaky" not in r.text and "refused" not in r.text.lower()
            assert c.get("/healthz").status_code == 200
    finally:
        app.state.engine.dispose()


def test_openapi_contains_only_expected_paths(client):
    paths = set(json.loads(client.get("/openapi.json").text)["paths"]) - {
        p for p in json.loads(client.get("/openapi.json").text)["paths"] if p.startswith("/_t")
    }
    # Single source of the expected surface: the machine-readable extract the drift checker uses.
    extract = json.loads(
        (Path(__file__).resolve().parents[3] / "docs/schema/endpoints.json").read_text()
    )
    assert paths == {e["path"] for e in extract["endpoints"]}


def test_one_client_cannot_lock_another_out_of_an_account(schema_factory):
    url = schema_factory()
    command.upgrade(alembic_config(url), "head")
    app = create_app(make_settings(url, client_ip_header="cf-connecting-ip"))
    attacker, owner = {"CF-Connecting-IP": "203.0.113.9"}, {"CF-Connecting-IP": "198.51.100.7"}
    body = {"email": "victim@example.test", "password": "wrong-password-123"}
    try:
        with TestClient(app) as c:

            def login(headers, email=body["email"]):
                return c.post("/api/v1/auth/login", json=body | {"email": email}, headers=headers)

            assert [login(attacker).status_code for _ in range(6)] == [401] * 5 + [429]
            assert login(owner).status_code == 401  # not blocked
            # spraying other addresses is capped per client
            codes = [login(attacker, f"u{i}@example.test").status_code for i in range(20)]
            assert codes == [401] * 15 + [429] * 5
    finally:
        app.state.engine.dispose()
