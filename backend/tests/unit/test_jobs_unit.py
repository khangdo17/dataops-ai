from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from dataops_ai.api.config import Settings
from dataops_ai.api.scheduler import build_scheduler, maybe_start_scheduler
from dataops_ai.jobs.cli import jobs_command, refusal_reason
from dataops_ai.jobs.registry import JOBS
from dataops_ai.jobs.runner import lock_key


def _engine():
    return create_engine("postgresql+psycopg://u:p@127.0.0.1:1/none")  # lazy, never connects


def test_lock_key_stable_distinct_and_int64():
    assert lock_key("a") == lock_key("a") and lock_key("a") != lock_key("b")
    for name in JOBS:
        assert -(2**63) <= lock_key(name) < 2**63


def test_refusal_matrix_enforces_single_scheduler_owner():
    assert refusal_reason("external", manual=False) is None
    assert refusal_reason("local", manual=False) is not None
    assert refusal_reason("off", manual=False) is not None
    for mode in ("off", "local", "external"):
        assert refusal_reason(mode, manual=True) is None


def test_cli_refuses_unattended_run_outside_external_mode(monkeypatch, capsys):
    monkeypatch.setenv("SCHEDULER_MODE", "local")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/none")
    assert jobs_command("run", "purge-expired-refresh-tokens", manual=False) == 2
    assert "refused" in capsys.readouterr().err


def test_cli_refuses_unknown_job(monkeypatch):
    monkeypatch.setenv("SCHEDULER_MODE", "external")
    assert jobs_command("run", "no-such-job", manual=False) == 2


def test_scheduler_only_starts_in_local_mode():
    engine, factory = _engine(), sessionmaker(_engine())
    for mode in ("off", "external"):
        s = Settings(app_env="dev", scheduler_mode=mode)
        assert maybe_start_scheduler(s, engine, factory) is None
    sched = maybe_start_scheduler(Settings(app_env="dev", scheduler_mode="local"), engine, factory)
    try:
        assert sched is not None and sched.running
        assert {j.id for j in sched.get_jobs()} == set(JOBS)
    finally:
        sched.shutdown(wait=False)


def test_scheduled_jobs_cannot_overlap_in_process():
    sched = build_scheduler(_engine(), sessionmaker(_engine()))
    for job in sched.get_jobs():
        assert job.max_instances == 1 and job.coalesce is True


def test_pooled_lock_urls_are_refused():
    from sqlalchemy.engine import make_url

    from dataops_ai.jobs.runner import pooled_url_reason

    bad = (
        "postgresql+psycopg://u:p@ep-x-pooler.region.aws.neon.tech/db",
        "postgresql+psycopg://u:p@db.example.com:6543/db",
        "postgresql+psycopg://u:p@db.example.com/db?pgbouncer=true",
    )
    for url in bad:
        assert pooled_url_reason(make_url(url)), url
    for url in (
        "postgresql+psycopg://u:p@ep-x.region.aws.neon.tech/db",
        "postgresql+psycopg://u:p@localhost:5432/db",
    ):
        assert pooled_url_reason(make_url(url)) is None, url


def test_run_job_refuses_pooled_lock_connection_before_connecting():
    from sqlalchemy import create_engine

    from dataops_ai.jobs.runner import run_job

    engine = create_engine("postgresql+psycopg://u:p@ep-x-pooler.example.invalid/db")
    result = run_job("collect-metadata", engine, None)  # type: ignore[arg-type]
    assert (result.status, result.detail) == ("failed", "pooled_lock_connection")
