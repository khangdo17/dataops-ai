"""Real-thread concurrency: one collector per pipeline at a time, no double write."""

import threading
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text

from dataops_ai.data_plane.repository import runs as repo
from tests.integration.data_plane.conftest import AQ, MP, ScriptedConnector


def test_second_collector_skips_while_first_holds_lock_then_no_double_write(dp):
    pid = dp.ids["market_pulse"]
    entered, release = threading.Event(), threading.Event()
    slow = ScriptedConnector()

    def block(kind, target):
        entered.set()
        assert release.wait(10)

    slow.before_call = block
    first = {}
    t = threading.Thread(target=lambda: first.update(r=dp.sync(slow).poll(pid)))
    t.start()
    assert entered.wait(10)
    second = dp.sync(ScriptedConnector()).poll(pid)  # while first is mid-cycle
    assert second.status == "skipped_locked" and second.fetched == 0
    release.set()
    t.join(10)
    assert first["r"].status == "ok"
    assert dp.scalar("select count(*) from pipeline_run") == 31  # written once
    third = dp.sync(ScriptedConnector()).poll(pid)  # lock was released
    assert third.status == "ok" and third.inserted == 0


def test_many_simultaneous_collectors_converge_without_duplicates(dp):
    pid = dp.ids["air_quality"]
    barrier = threading.Barrier(8)

    def go(_):
        barrier.wait(10)
        return dp.sync(ScriptedConnector()).poll(pid)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(go, range(8)))
    assert {r.status for r in results} <= {"ok", "skipped_locked"}
    assert any(r.status == "ok" for r in results)
    assert sum(r.inserted for r in results) == 24  # every row inserted exactly by one cycle...
    assert dp.scalar("select count(*) from pipeline_run") == 24  # ...and never duplicated
    assert dp.scalar("select count(distinct external_run_key) from pipeline_run") == 24
    assert dp.scalar("select count(*) from pipeline_run_source_result") == 48
    st = dp.sync_state("air_quality")
    assert st.last_seen_external_id == 24 and st.collector_lock_held_until is None
    # every cycle that ran drew a distinct sequence number
    ran = [r.cycle_seq for r in results if r.cycle_seq is not None]
    assert len(ran) == len(set(ran))


def test_different_pipelines_do_not_block_each_other(dp):
    gate, release = threading.Event(), threading.Event()
    slow = ScriptedConnector()

    def block(kind, target):
        if target.slug == "air_quality":
            gate.set()
            assert release.wait(10)

    slow.before_call = block
    out = {}
    t = threading.Thread(target=lambda: out.update(a=dp.sync(slow).poll(dp.ids["air_quality"])))
    t.start()
    assert gate.wait(10)
    mp = dp.sync(slow).poll(dp.ids["market_pulse"])  # other pipeline proceeds
    assert mp.status == "ok" and mp.inserted == 31
    release.set()
    t.join(10)
    assert out["a"].status == "ok" and out["a"].inserted == 24


def test_concurrent_stale_and_fresh_writers_never_regress(dp):
    """Many threads apply interleaved seqs of the same row; the highest seq always wins."""
    pid = dp.ids["market_pulse"]
    engine = dp.sync(ScriptedConnector())
    from dataops_ai.data_plane.sync import SyncResult

    base = {
        "id": 500,
        "run_at": "2026-12-15T10:00:00Z",
        "status": "success",
        "rows_written": 1,
        "duration_ms": 1,
        "error_msg": None,
        "sources": {"crypto": True, "exchange": True, "vnindex": True},
    }

    def apply(seq):
        row = dict(base, rows_written=seq)  # value encodes the seq that produced it
        engine._apply(pid, MP, 300, [row], seq, SyncResult("market_pulse", "ok"))

    seqs = list(range(1, 41))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(apply, reversed(seqs)))
    row = dp.q("select rows_processed, last_applied_cycle_seq from pipeline_run")
    assert len(row) == 1 and tuple(row[0]) == (40, 40)


def test_dead_session_releases_collector_lock(dp):
    pid = dp.ids["market_pulse"]
    c1 = dp.engine.connect()
    assert repo.try_collector_lock(c1, pid)
    c2 = dp.engine.connect()
    assert repo.try_collector_lock(c2, pid) is False
    c1.invalidate()  # simulates the holder's process/session dying without unlocking
    c1.close()
    # new session can take it: Postgres released the lock when the session ended
    for _ in range(50):
        if repo.try_collector_lock(c2, pid):
            break
    else:
        raise AssertionError("lock was not released")
    repo.release_collector_lock(c2, pid)
    c2.close()
    assert AQ and text  # keep imports used
