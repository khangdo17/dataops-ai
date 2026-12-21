# ruff: noqa: E501
"""Concurrency: real threads, and real OS processes (the CLI and a raw detector worker).

Guarantees asserted are the database's: UNIQUE (pipeline_id, type, dedup_key), the partial
unique index for episode types, the pipeline/incident row locks and the atomic state+event
trigger. Detection stays at-least-once; there is no exactly-once claim.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

from dataops_ai.control_plane.detection.runner import detect_pipeline, load_config
from dataops_ai.control_plane.incidents import service
from tests.integration.control_plane.conftest import NOW, OPERATOR, OPERATOR_B

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

WORKER = """
import json, os, sys, time, uuid
from datetime import datetime
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

mode, who = sys.argv[1], sys.argv[2]
now = datetime.fromisoformat(os.environ["WORKER_NOW"])
factory = sessionmaker(create_engine(os.environ["DATABASE_URL"]), expire_on_commit=False)
print("ready", flush=True)
while time.time() < float(os.environ["START_AT"]):
    time.sleep(0.0005)
if mode == "detect":
    from dataops_ai.control_plane.detection.runner import run_detection
    print(json.dumps(run_detection(factory, lambda: now).as_detail()))
else:
    from dataops_ai.control_plane.incidents import service
    try:
        with factory() as s, s.begin():
            service.reopen(s, uuid.UUID(os.environ["INC"]), uuid.UUID(who), now)
        print(json.dumps({"ok": True}))
    except service.TransitionConflict as e:
        print(json.dumps({"ok": False, "code": e.code}))
"""


def _env(url, **extra):
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL_DIRECT"}
    env.update(
        DATABASE_URL=url,
        COLLECTION_ENABLED="true",
        CONNECTOR_MODE="fixture",
        ALLOW_UPSTREAM_ACCESS="false",
        SCHEDULER_MODE="external",
        **extra,
    )
    return env


def _spawn(argv, env):
    return subprocess.Popen(  # noqa: S603 - fixed argv, test-controlled
        argv, cwd=BACKEND_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )


def _workers(cp, specs, extra_env=None, lead=1.5):
    """Start workers, wait until all are ready, release them together; return their output."""
    start = time.time() + lead
    procs = []
    for mode, who in specs:
        env = _env(cp.url, WORKER_NOW=cp.base.isoformat(), START_AT=str(start), **(extra_env or {}))
        procs.append(_spawn([sys.executable, "-c", WORKER, mode, who], env))
    outs = []
    for p in procs:
        out, _ = p.communicate(timeout=180)
        assert p.returncode == 0, out
        outs.append(json.loads(out.strip().splitlines()[-1]))
    return outs


def _scenario(cp):
    """3 failed runs, a partial streak and a freshness breach on the other pipeline."""
    cp.quiet_freshness()
    for h in (3, 2, 1):
        cp.run("partial", h)
    for h in (5, 6, 7):
        cp.run("failed", h)
    cp.q("delete from pipeline_run where pipeline_id=:p", p=cp.ids["market_pulse"])
    cp.q("update pipeline set freshness_threshold_seconds=100 where slug='market_pulse'")
    cp.run("stuck", 4, ended=False)


EXPECTED = {
    ("air_quality", "run_failed"): 3,
    ("air_quality", "run_partial_streak"): 1,
    ("air_quality", "run_stuck"): 1,
    ("market_pulse", "freshness_sla_breach"): 1,
}


def _shape(cp):
    rows = cp.q(
        "select p.slug, i.type, count(*) from incident i join pipeline p on p.id=i.pipeline_id"
        " group by 1,2"
    )
    return {(r[0], r[1]): r[2] for r in rows}


def test_threads_racing_detectors_one_incident_per_key(cp):
    _scenario(cp)
    with cp.factory() as s:
        cfg = load_config(s)
    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def work():
        try:
            barrier.wait()
            for pid in cp.ids.values():
                detect_pipeline(cp.factory, pid, cfg, cp.base)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert _shape(cp) == EXPECTED
    cp.check_invariants()
    before = cp.totals()
    cp.tick()
    assert cp.totals() == before  # converged: another tick writes nothing


def test_threads_racing_operator_reopens_exactly_one_wins(cp):
    cp.run("failed", 2)
    cp.tick()
    iid = cp.incidents()[0][0]
    with cp.factory() as s, s.begin():
        service.close_no_action(s, iid, OPERATOR, NOW)
    results = []
    barrier = threading.Barrier(6)

    def reopen(op):
        barrier.wait()
        try:
            with cp.factory() as s, s.begin():
                service.reopen(s, iid, op, NOW)
            results.append("ok")
        except service.TransitionConflict as e:
            results.append(e.code)

    ops = [OPERATOR, OPERATOR_B] * 3
    threads = [threading.Thread(target=reopen, args=(o,)) for o in ops]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 1
    assert results.count("INCIDENT_STATE_CONFLICT") == 5
    assert cp.events(iid).count("reopened") == 1
    cp.check_invariants()


def test_threads_acknowledge_race_one_winner(cp):
    cp.run("failed", 2)
    cp.tick()
    iid = cp.incidents()[0][0]
    results = []
    barrier = threading.Barrier(5)

    def ack(op):
        barrier.wait()
        try:
            with cp.factory() as s, s.begin():
                service.acknowledge(s, iid, op, NOW)
            results.append("ok")
        except service.TransitionConflict as e:
            results.append(e.code)

    ts = [threading.Thread(target=ack, args=(OPERATOR if i % 2 else OPERATOR_B,)) for i in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("ok") == 1 and results.count("ALREADY_ACKNOWLEDGED") == 4
    cp.check_invariants()


def test_processes_racing_detectors(cp):
    _scenario(cp)
    outs = _workers(cp, [("detect", "-")] * 6)
    assert all(o["pipelines_failed"] == 0 for o in outs)
    assert sum(o["created"] for o in outs) == sum(EXPECTED.values())  # each key created once
    assert _shape(cp) == EXPECTED
    cp.check_invariants()
    before = cp.totals()
    assert sum(o["created"] for o in _workers(cp, [("detect", "-")] * 4)) == 0
    assert cp.totals() == before


def test_processes_detector_vs_operator_reopen_storm(cp):
    """A freshness incident closed while still breached: 4 detector processes and 4 operator
    processes race to reopen the same row. The incident row lock allows exactly one reopen;
    everyone else observes the new state (detector no-ops, operators get 409)."""
    cp.q("delete from pipeline_run where pipeline_id=:p", p=cp.ids["air_quality"])
    cp.tick()
    iid = cp.incidents(type_="freshness_sla_breach")[0][0]
    with cp.factory() as s, s.begin():
        service.close_no_action(s, iid, OPERATOR, NOW)
    specs = [("detect", "-")] * 4 + [("reopen", str(OPERATOR)), ("reopen", str(OPERATOR_B))] * 2
    outs = _workers(cp, specs, extra_env={"INC": str(iid)})
    op_ok = sum(1 for o in outs if o.get("ok") is True)
    det_reopened = sum(o.get("reopened", 0) for o in outs)
    assert op_ok + det_reopened == 1
    assert all(o["code"] == "INCIDENT_STATE_CONFLICT" for o in outs if o.get("ok") is False)
    assert cp.events(iid).count("reopened") == 1
    assert len(cp.incidents(type_="freshness_sla_breach")) == 1
    assert cp.incidents(type_="freshness_sla_breach")[0][2] == "reopened"
    cp.check_invariants()


def test_cli_processes_detect_incidents(cp):
    """>=4 real `python -m dataops_ai.cli jobs run detect-incidents --manual` processes on the
    real clock. The per-job advisory lock lets one run at a time; losers report skipped_locked
    or run afterwards; the end state is the same either way."""
    real_now = datetime.now(UTC)
    cp.base = real_now
    cp.q("update pipeline set created_at=:c", c=real_now - timedelta(days=30))
    cp.q("delete from pipeline_run")
    cp.poll("air_quality")
    cp.poll("market_pulse")
    cp.fresh_success("air_quality")
    cp.fresh_success("market_pulse")
    cp.run("failed", 1)
    cp.run("failed", 2, slug="market_pulse")
    procs = [
        _spawn(
            [sys.executable, "-m", "dataops_ai.cli", "jobs", "run", "detect-incidents", "--manual"],
            _env(cp.url),
        )
        for _ in range(5)
    ]
    outs = []
    for p in procs:
        out, _ = p.communicate(timeout=180)
        assert p.returncode == 0, out
        outs.append(out)
    assert any("detect-incidents: ok" in o for o in outs)
    assert all("ok" in o or "skipped_locked" in o for o in outs)
    assert _shape(cp) == {("air_quality", "run_failed"): 1, ("market_pulse", "run_failed"): 1}
    cp.check_invariants()
