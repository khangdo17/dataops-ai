"""collect-metadata / reconcile-metadata through run_job in both scheduler modes."""

from dataops_ai.api.config import DatabaseSettings, Settings
from dataops_ai.api.scheduler import build_scheduler
from dataops_ai.data_plane.collectors.base import ConnectorTransientError
from dataops_ai.jobs.cli import jobs_command
from dataops_ai.jobs.registry import JOBS
from dataops_ai.jobs.runner import run_job
from tests.integration.data_plane.conftest import ScriptedConnector


def settings(**kw):
    return DatabaseSettings(database_url="unused", **kw)


def test_jobs_registered_with_contract_intervals():
    assert JOBS["collect-metadata"].interval_minutes == 30
    assert JOBS["reconcile-metadata"].interval_minutes == 1440


def test_disabled_by_default_collects_nothing(dp):
    for name in ("collect-metadata", "reconcile-metadata"):
        r = run_job(name, dp.engine, dp.factory, settings())
        assert r.status == "ok" and r.detail == {"skipped_disabled": 1}
    assert dp.scalar("select count(*) from pipeline_run") == 0
    assert dp.scalar("select count(*) from sync_state where last_poll_at is not null") == 0


def test_enabled_fixture_mode_collects_both_pipelines_then_is_idempotent(dp):
    s = settings(collection_enabled=True)
    r = run_job("collect-metadata", dp.engine, dp.factory, s)
    assert r.status == "ok"
    assert r.detail["pipelines_ok"] == 2 and r.detail["inserted"] == 24 + 31
    assert dp.scalar("select count(*) from pipeline_run") == 55
    again = run_job("collect-metadata", dp.engine, dp.factory, s)
    assert again.detail["inserted"] == 0 and again.detail["pipelines_ok"] == 2
    rec = run_job("reconcile-metadata", dp.engine, dp.factory, s)
    assert rec.status == "ok" and rec.detail["inserted"] == 0
    assert dp.scalar("select count(*) from pipeline_run") == 55


def test_one_connector_error_does_not_skip_the_other(dp):
    conn = ScriptedConnector()
    conn.fail_times = -1

    def only_aq(kind, target):
        if target.slug != "air_quality":
            conn.fail_with = None
        else:
            conn.fail_with = ConnectorTransientError("HTTP 503")

    conn.before_call = only_aq
    r = run_job(
        "collect-metadata",
        dp.engine,
        dp.factory,
        settings(collection_enabled=True),
        connector_factory=lambda: conn,
    )
    assert r.status == "ok"  # connector failures are health signals, not job failures
    assert r.detail["pipelines_connector_error"] == 1 and r.detail["pipelines_ok"] == 1
    assert dp.sync_state("air_quality").connector_health == "error"
    assert dp.sync_state("market_pulse").connector_health == "ok"
    assert dp.scalar("select count(*) from pipeline_run") == 31


def test_unexpected_failure_on_one_pipeline_is_isolated_but_fails_the_job(dp):
    conn = ScriptedConnector()

    def boom(kind, target):
        if target.slug == "air_quality":
            raise RuntimeError("bug in connector")

    conn.before_call = boom
    r = run_job(
        "collect-metadata",
        dp.engine,
        dp.factory,
        settings(collection_enabled=True),
        connector_factory=lambda: conn,
    )
    assert r.status == "failed" and r.detail == "CollectionFailed"
    assert dp.scalar("select count(*) from pipeline_run") == 31  # market_pulse still collected
    assert dp.sync_state("air_quality").collector_lock_held_until is None


def test_http_mode_without_allow_upstream_access_is_refused(dp):
    s = settings(collection_enabled=True, connector_mode="http", allow_upstream_access=False)
    r = run_job("collect-metadata", dp.engine, dp.factory, s)
    assert r.status == "failed" and r.detail == "ConnectorConfigError"
    assert dp.scalar("select count(*) from pipeline_run") == 0


def test_http_mode_with_placeholder_refs_records_connector_error_no_network(dp, monkeypatch):
    # Seed placeholders ("unconfigured-*") are refused by HttpConnector before any request.
    monkeypatch.delenv("AIR_QUALITY_SUPABASE_KEY", raising=False)
    s = settings(collection_enabled=True, connector_mode="http", allow_upstream_access=True)
    r = run_job("collect-metadata", dp.engine, dp.factory, s)
    assert r.status == "ok" and r.detail["pipelines_connector_error"] == 2
    st = dp.sync_state("air_quality")
    assert st.connector_health == "error" and "placeholder" in st.last_poll_error


def test_external_mode_cli_runs_job(dp, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", dp.url)
    monkeypatch.setenv("SCHEDULER_MODE", "external")
    monkeypatch.setenv("COLLECTION_ENABLED", "true")
    monkeypatch.setenv("CONNECTOR_MODE", "fixture")
    assert jobs_command("run", "collect-metadata", manual=False) == 0
    assert "pipelines_ok" in capsys.readouterr().out
    assert dp.scalar("select count(*) from pipeline_run") == 55


def test_external_mode_cli_kill_switch(dp, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", dp.url)
    monkeypatch.setenv("SCHEDULER_MODE", "external")
    monkeypatch.delenv("COLLECTION_ENABLED", raising=False)
    assert jobs_command("run", "reconcile-metadata", manual=False) == 0
    assert "skipped_disabled" in capsys.readouterr().out
    assert dp.scalar("select count(*) from pipeline_run") == 0


def test_local_mode_scheduler_invokes_collection_job(dp, monkeypatch):
    monkeypatch.setenv("COLLECTION_ENABLED", "true")
    monkeypatch.setenv("CONNECTOR_MODE", "fixture")
    sched = build_scheduler(dp.engine, dp.factory)
    jobs = {j.id: j for j in sched.get_jobs()}
    assert {"collect-metadata", "reconcile-metadata"} <= set(jobs)
    assert jobs["collect-metadata"].trigger.interval.total_seconds() == 30 * 60
    assert jobs["reconcile-metadata"].trigger.interval.total_seconds() == 1440 * 60
    result = jobs["collect-metadata"].func(
        *jobs["collect-metadata"].args
    )  # what the scheduler runs
    assert result.status == "ok" and result.detail["pipelines_ok"] == 2
    assert dp.scalar("select count(*) from pipeline_run") == 55


def test_local_mode_does_not_start_when_not_local():
    s = Settings(
        app_env="test",
        database_url="postgresql+psycopg://x:y@localhost/z",
        jwt_secret="a-very-strong-secret-value-0123456789",
        scheduler_mode="external",
    )
    from dataops_ai.api.scheduler import maybe_start_scheduler

    assert maybe_start_scheduler(s, None, None) is None


def test_job_and_collector_locks_are_separate_namespaces(dp):
    """A held job-level lock makes the job skip; collector locks are independent keys."""
    from sqlalchemy import text

    from dataops_ai.jobs.runner import lock_key

    with dp.engine.connect() as other:
        other.execute(text("select pg_advisory_lock(:k)"), {"k": lock_key("collect-metadata")})
        r = run_job("collect-metadata", dp.engine, dp.factory, settings(collection_enabled=True))
        assert r.status == "skipped_locked"
        other.execute(text("select pg_advisory_unlock(:k)"), {"k": lock_key("collect-metadata")})
