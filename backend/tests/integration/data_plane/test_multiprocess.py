"""Multi-process behavior against real local PostgreSQL (synthetic fixtures, no network).

Each worker is a separate OS process running the real CLI, so these exercise what thread tests
cannot: session-lock exclusion across server backends and lock release when a holder dies
without cleanup. Not covered (see ADR 0010): a transaction pooler in front of Postgres.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

HOLDER = """
import os, sys, time
from sqlalchemy import create_engine, text
from dataops_ai.jobs.runner import lock_key
engine = create_engine(os.environ["HOLD_URL"])
conn = engine.connect()
if sys.argv[1] == "job":
    k = lock_key(sys.argv[2])
    got = conn.execute(text("select pg_try_advisory_lock(:k)"), {"k": k}).scalar_one()
else:
    got = conn.execute(
        text("select pg_try_advisory_lock(hashtext('dataops_ai.collector'), hashtext(:p))"),
        {"p": sys.argv[2]},
    ).scalar_one()
conn.commit()
print("locked" if got else "not-locked", flush=True)
time.sleep(120)
"""


def _env(url: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL_DIRECT",)}
    env.update(
        DATABASE_URL=url,
        COLLECTION_ENABLED="true",
        CONNECTOR_MODE="fixture",
        ALLOW_UPSTREAM_ACCESS="false",
        SCHEDULER_MODE="external",
    )
    return env


def _cli(url: str, *args: str) -> subprocess.Popen:
    return subprocess.Popen(  # noqa: S603 - fixed argv, test-controlled
        [sys.executable, "-m", "dataops_ai.cli", *args],
        cwd=BACKEND_DIR,
        env=_env(url),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _holder(url: str, kind: str, key: str) -> subprocess.Popen:
    env = _env(url)
    env["HOLD_URL"] = url
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, test-controlled
        [sys.executable, "-c", HOLDER, kind, key],
        cwd=BACKEND_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout.readline().strip() == "locked"
    return proc


def _collect(url: str):
    p = _cli(url, "jobs", "run", "collect-metadata", "--manual")
    out, _ = p.communicate(timeout=120)
    return p.returncode, out


def test_concurrent_processes_converge_without_duplicates(dp):
    procs = [_cli(dp.url, "jobs", "run", "collect-metadata", "--manual") for _ in range(4)]
    results = [(p.wait(timeout=180), p.stdout.read()) for p in procs]
    assert all(rc == 0 for rc, _ in results), results
    statuses = [out for _, out in results]
    assert any("job collect-metadata: ok" in o for o in statuses), statuses
    assert all(("ok" in o) or ("skipped_locked" in o) for o in statuses), statuses
    assert dp.scalar("select count(*) from pipeline_run") == 55
    assert (
        dp.scalar(
            "select count(*) from (select distinct pipeline_id, external_run_key "
            "from pipeline_run) d"
        )
        == 55
    )
    assert (
        dp.scalar("select count(*) from sync_state where collector_lock_held_until is not null")
        == 0
    )


def test_job_lock_held_by_another_process_skips_then_crash_releases_it(dp):
    holder = _holder(dp.url, "job", "collect-metadata")
    try:
        rc, out = _collect(dp.url)
        assert rc == 0 and "skipped_locked" in out, out
        assert dp.scalar("select count(*) from pipeline_run") == 0
    finally:
        holder.kill()  # SIGKILL: no unlock, no cleanup; the session just disappears
        holder.wait(timeout=10)
    deadline = time.time() + 15
    while True:
        rc, out = _collect(dp.url)
        if "skipped_locked" not in out or time.time() > deadline:
            break
        time.sleep(0.5)
    assert rc == 0 and "job collect-metadata: ok" in out, out
    assert dp.scalar("select count(*) from pipeline_run") == 55


def test_pipeline_lock_held_elsewhere_skips_only_that_pipeline(dp):
    holder = _holder(dp.url, "pipeline", str(dp.ids["air_quality"]))
    try:
        rc, out = _collect(dp.url)
        assert rc == 0, out
        assert (
            dp.scalar(
                "select count(*) from pipeline_run r join pipeline p on p.id = r.pipeline_id "
                "where p.slug = 'market_pulse'"
            )
            == 31
        )
        assert (
            dp.scalar(
                "select count(*) from pipeline_run r join pipeline p on p.id = r.pipeline_id "
                "where p.slug = 'air_quality'"
            )
            == 0
        )
    finally:
        holder.kill()
        holder.wait(timeout=10)
