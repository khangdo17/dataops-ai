"""Migrations 0002/0003 up/down + DB-enforced structural constraints (raw SQL)."""

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from dataops_ai.data_plane.migration_runner import alembic_config, head_revision

PHASE1 = {"operator_account", "refresh_token"}
PHASE2 = {
    "pipeline",
    "source",
    "pipeline_connector_credential",
    "pipeline_run",
    "pipeline_run_source_result",
    "sync_state",
}


PHASE3 = {"incident", "incident_event", "detection_rule_config", "detection_setting"}
PHASE4 = {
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


PHASE5 = {"recovery_action", "recovery_audit_event", "simulation_run"}


def test_migration_0002_0003_up_down_up(schema_factory):
    url = schema_factory()
    cfg = alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(cfg, "head")
        assert set(inspect(engine).get_table_names()) == (
            PHASE1 | PHASE2 | PHASE3 | PHASE4 | PHASE5 | {"alembic_version"}
        )
        assert head_revision() == "0009"
        command.downgrade(cfg, "0005")  # Phase 4 gone, Phase 3 intact
        assert set(inspect(engine).get_table_names()) == (
            PHASE1 | PHASE2 | PHASE3 | {"alembic_version"}
        )
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "0003")  # Phase 3 gone, Phase 2 intact
        assert set(inspect(engine).get_table_names()) == PHASE1 | PHASE2 | {"alembic_version"}
        assert "connector_unavailable_threshold" not in {
            c["name"] for c in inspect(engine).get_columns("pipeline")
        }
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "0001")  # Phase 1 tables untouched
        assert set(inspect(engine).get_table_names()) == PHASE1 | {"alembic_version"}
        command.downgrade(cfg, "base")
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
        command.upgrade(cfg, "head")
        assert PHASE2 <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_partial_open_run_index_exists(migrated_url):
    engine = create_engine(migrated_url)
    with engine.connect() as c:
        defs = (
            c.execute(text("select indexdef from pg_indexes where tablename='pipeline_run'"))
            .scalars()
            .all()
        )
    engine.dispose()
    assert any("running" in d and "stuck" in d and "WHERE" in d for d in defs)


REAL = (
    "insert into pipeline (slug, display_name, repo_url, supabase_project_ref, run_metadata_table,"
    " declared_schedule, declared_schedule_interval_seconds, job_timeout_seconds,"
    " has_run_id_correlator, freshness_threshold_seconds, is_simulated) values "
    "(:slug, 'x', :repo, :ref, :tbl, 'cron', 60, 60, false, 100, :sim)"
)


@pytest.fixture
def conn(clean_db):
    engine = create_engine(clean_db)
    yield engine
    engine.dispose()


def _exec(engine, sql, **p):
    with engine.begin() as c:
        return c.execute(text(sql), p)


def _pipeline(engine, slug, sim=False, repo="https://example.invalid/x", ref="r", tbl="t"):
    return _exec(
        engine, REAL + " returning id", slug=slug, repo=repo, ref=ref, tbl=tbl, sim=sim
    ).scalar_one()


def test_pipeline_check_constraints(conn):
    _pipeline(conn, "real_one")
    _pipeline(conn, "sim_demo_1", sim=True, repo=None, ref=None, tbl=None)
    with pytest.raises(IntegrityError, match="simulated_slug"):
        _pipeline(conn, "not_prefixed", sim=True, repo=None, ref=None, tbl=None)
    with pytest.raises(IntegrityError, match="real_identity"):
        _pipeline(conn, "real_two", repo=None)
    with pytest.raises(IntegrityError, match="real_identity"):
        _pipeline(conn, "real_three", tbl=None)
    with pytest.raises(IntegrityError):  # slug unique
        _pipeline(conn, "real_one")
    with pytest.raises(IntegrityError, match="positive_thresholds"):
        _exec(conn, REAL.replace("100,", "0,"), slug="z", repo="r", ref="r", tbl="t", sim=False)


CRED = (
    "insert into pipeline_connector_credential (pipeline_id, pipeline_is_simulated, "
    "secret_reference, credential_kind) values (:p, :s, :ref, :kind)"
)


def test_credential_cannot_attach_to_simulated_pipeline(conn):
    real = _pipeline(conn, "real_one")
    sim = _pipeline(conn, "sim_demo_1", sim=True, repo=None, ref=None, tbl=None)
    _exec(conn, CRED, p=real, s=False, ref="AIR_QUALITY_SUPABASE_KEY", kind="supabase_anon_key")
    # lying about the flag -> composite FK finds no (sim_id, false) tuple
    with pytest.raises(IntegrityError, match="fk_pipeline_connector_credential"):
        _exec(conn, CRED, p=sim, s=False, ref="SIM_KEY_NAME", kind="supabase_anon_key")
    # honest flag -> CHECK refuses anything but false
    with pytest.raises(IntegrityError, match="real_only"):
        _exec(conn, CRED, p=sim, s=True, ref="SIM_KEY_NAME", kind="supabase_anon_key")
    with pytest.raises(IntegrityError):  # UNIQUE(pipeline_id)
        _exec(conn, CRED, p=real, s=False, ref="OTHER_KEY_NAME", kind="supabase_anon_key")


@pytest.mark.parametrize("ref", ["lower_case", "AB", "1ABC", "HAS SPACE", "A" * 65, "KEY-DASH"])
def test_secret_reference_must_be_env_var_name(conn, ref):
    pid = _pipeline(conn, "real_one")
    with pytest.raises(IntegrityError, match="secret_reference"):
        _exec(conn, CRED, p=pid, s=False, ref=ref, kind="supabase_anon_key")


@pytest.mark.parametrize("kind", ["service_role", "supabase_service_role", "", "anon"])
def test_service_role_is_unrepresentable(conn, kind):
    pid = _pipeline(conn, "real_one")
    with pytest.raises(IntegrityError, match="credential_kind"):
        _exec(conn, CRED, p=pid, s=False, ref="VALID_KEY_NAME", kind=kind)
    _exec(conn, CRED, p=pid, s=False, ref="VALID_KEY_NAME", kind="supabase_scoped_read_role")


RUN = (
    "insert into pipeline_run (pipeline_id, is_simulated, external_run_key, started_at, "
    "raw_status, normalized_status, source_payload, content_hash) values "
    "(:p, :s, :k, now(), 'x', :ns, '{}'::jsonb, 'h')"
)


def test_simulation_isolation_pipeline_run_composite_fk(conn):
    real = _pipeline(conn, "real_one")
    sim = _pipeline(conn, "sim_demo_1", sim=True, repo=None, ref=None, tbl=None)
    _exec(conn, RUN, p=real, s=False, k="a", ns="succeeded")
    _exec(conn, RUN, p=sim, s=True, k="a", ns="failed")  # honestly stamped simulated: allowed
    with pytest.raises(IntegrityError, match="fk_pipeline_run_pipeline_id_pipeline"):
        _exec(conn, RUN, p=sim, s=False, k="b", ns="failed")  # simulated run posing as real
    with pytest.raises(IntegrityError, match="fk_pipeline_run_pipeline_id_pipeline"):
        _exec(conn, RUN, p=real, s=True, k="b", ns="failed")  # real run posing as simulated
    with pytest.raises(IntegrityError):  # UNIQUE(pipeline_id, external_run_key)
        _exec(conn, RUN, p=real, s=False, k="a", ns="succeeded")
    with pytest.raises(IntegrityError, match="normalized_status"):
        _exec(conn, RUN, p=real, s=False, k="c", ns="bogus")
    for ok in ("running", "succeeded", "partial", "failed", "stuck", "unknown"):
        _exec(conn, RUN, p=real, s=False, k=f"ok-{ok}", ns=ok)


def test_sync_state_enums(conn):
    pid = _pipeline(conn, "real_one")
    _exec(conn, "insert into sync_state (pipeline_id) values (:p)", p=pid)
    row = _exec(
        conn,
        "select connector_health, consecutive_poll_failures, next_cycle_seq, "
        "open_run_watch_list from sync_state",
    ).one()
    assert tuple(row) == ("ok", 0, 1, [])
    with pytest.raises(IntegrityError, match="connector_health"):
        _exec(conn, "update sync_state set connector_health='degraded'")
    with pytest.raises(IntegrityError, match="last_poll_status"):
        _exec(conn, "update sync_state set last_poll_status='meh'")
