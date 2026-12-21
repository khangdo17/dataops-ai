"""Sync engine (DATA_MODEL 6.1-6.8) against real Postgres with synthetic fixtures only."""

import copy
import json
from datetime import UTC, datetime, timedelta

import pytest

from dataops_ai.data_plane.collectors.base import (
    ConnectorAuthError,
    ConnectorTransientError,
)
from dataops_ai.data_plane.collectors.fixture import FIXTURE_DIR
from dataops_ai.data_plane.normalize import normalize_run
from dataops_ai.data_plane.repository import runs as repo
from dataops_ai.data_plane.sync import SyncLimits
from tests.integration.data_plane.conftest import AQ, FIXED_NOW, MP, ScriptedConnector


def fixture_rows(table):
    return json.loads((FIXTURE_DIR / f"{table}.json").read_text())


def aq_connector(rows=None):
    return ScriptedConnector({AQ: rows if rows is not None else fixture_rows(AQ), MP: []})


def mp_connector(rows=None):
    return ScriptedConnector({MP: rows if rows is not None else fixture_rows(MP), AQ: []})


def test_poll_loads_runs_children_cursor_and_health(dp):
    res = dp.sync(aq_connector()).poll(dp.ids["air_quality"])
    assert res.status == "ok" and res.inserted == 24 and res.fetched >= 24
    assert dp.scalar("select count(*) from pipeline_run") == 24
    assert dp.scalar("select count(*) from pipeline_run_source_result") == 48  # 2 per run
    st = dp.sync_state("air_quality")
    assert st.last_seen_external_id == 24 and st.connector_health == "ok"
    assert st.consecutive_poll_failures == 0 and st.last_successful_poll_at is not None
    assert st.last_poll_status == "ok" and st.collector_lock_held_until is None
    # sequence: reserved before the call, one per cycle
    assert st.next_cycle_seq == 2 and res.cycle_seq == 1
    # sanitized error text stored, raw payload verbatim
    summary = dp.scalar("select error_summary from pipeline_run where external_id = 5")
    assert "notasecret" not in summary and "[REDACTED]" in summary
    payload = dp.scalar("select source_payload::text from pipeline_run where external_id = 5")
    assert "notasecret" in payload  # source_payload is the raw row; never fed to LLM/embeddings


def test_idempotency_identical_replay_is_data_noop(dp):
    pid = dp.ids["market_pulse"]
    dp.sync(mp_connector()).poll(pid)
    before = dp.run_rows("market_pulse")
    children_before = dp.q("select * from pipeline_run_source_result order by id")
    dp.q("select 1")
    with dp.engine.begin() as c:  # force a full re-read of the same upstream window
        c.exec_driver_sql("update sync_state set last_seen_external_id = null")
    res = dp.sync(mp_connector(), now=FIXED_NOW + timedelta(hours=1)).poll(pid)
    assert res.inserted == 0 and res.updated == 0 and res.unchanged >= 31
    after = dp.run_rows("market_pulse")
    for (
        key,
        row,
    ) in before.items():  # everything but the guard sequence is identical (incl. synced_at)
        assert row[:4] == after[key][:4] and row[5:] == after[key][5:]
        assert after[key][4] > row[4]  # guard sequence advanced monotonically
    assert dp.q("select * from pipeline_run_source_result order by id") == children_before


def test_out_of_order_replay_does_not_regress(dp):
    """A stale (lower-seq) response applied after a fresher one is a no-op (6.1)."""
    pid = dp.ids["air_quality"]
    engine = dp.sync(aq_connector())
    old = copy.deepcopy(fixture_rows(AQ)[13])  # id 14: running
    new = copy.deepcopy(old)
    new.update(status="success", ended_at="2026-12-14T14:09:00Z", open_meteo_status="success")
    from dataops_ai.data_plane.sync import SyncResult

    r1, r2 = SyncResult("air_quality", "ok"), SyncResult("air_quality", "ok")
    engine._apply(pid, AQ, 900, [new], seq=5, result=r1)  # newer cycle commits first
    engine._apply(pid, AQ, 900, [old], seq=4, result=r2)  # stale retry arrives afterwards
    assert (r1.inserted, r2.stale_skipped, r2.updated) == (1, 1, 0)
    row = dp.q("select raw_status, normalized_status from pipeline_run")[0]
    assert tuple(row) == ("success", "succeeded")
    # an unchanged row seen by a newer cycle still bumps the guard, protecting against older data
    r3, r4 = SyncResult("air_quality", "ok"), SyncResult("air_quality", "ok")
    engine._apply(pid, AQ, 900, [new], seq=7, result=r3)
    engine._apply(pid, AQ, 900, [old], seq=6, result=r4)
    assert r3.unchanged == 1 and r4.stale_skipped == 1
    assert dp.q("select raw_status from pipeline_run")[0][0] == "success"
    # the raw SQL guard itself, bypassing the pre-read
    with dp.factory() as s, s.begin():
        n = normalize_run(AQ, old, job_timeout_seconds=900, now=FIXED_NOW)
        assert repo.upsert_run(s, pid, n, 3, repo.source_ids_by_key(s, pid), FIXED_NOW) is False
    assert dp.q("select raw_status from pipeline_run")[0][0] == "success"


def test_checkpoint_atomicity_fault_mid_cycle_then_rerun_converges(dp, monkeypatch):
    pid = dp.ids["air_quality"]
    limits = SyncLimits(page_size=10)
    real_upsert = repo.upsert_run
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 15:  # fifth row of page 2
            raise RuntimeError("injected crash mid-page")
        return real_upsert(*a, **k)

    monkeypatch.setattr(repo, "upsert_run", flaky)
    with pytest.raises(RuntimeError, match="injected"):
        dp.sync(aq_connector(), limits=limits).poll(pid)
    st = dp.sync_state("air_quality")
    # page 1 committed with its checkpoint; page 2 rolled back entirely with the OLD checkpoint
    assert st.last_seen_external_id == 10
    assert dp.scalar("select count(*) from pipeline_run") == 10
    assert dp.scalar("select max(external_id) from pipeline_run") == 10
    assert st.collector_lock_held_until is None and st.connector_health == "ok"
    # advisory lock was released despite the crash
    monkeypatch.setattr(repo, "upsert_run", real_upsert)
    res = dp.sync(aq_connector(), limits=limits).poll(pid)
    assert res.status == "ok"
    assert dp.scalar("select count(*) from pipeline_run") == 24
    assert dp.sync_state("air_quality").last_seen_external_id == 24


def test_keyset_pagination_cap_never_skips_and_late_rows_are_picked_up(dp):
    pid = dp.ids["air_quality"]
    rows = fixture_rows(AQ)
    conn = aq_connector(rows[:20])
    limits = SyncLimits(page_size=5, max_pages_per_poll=2)
    res = dp.sync(conn, limits=limits).poll(pid)
    assert res.truncated and res.pages == 2
    assert dp.sync_state("air_quality").last_seen_external_id == 10  # no optimistic jump
    assert dp.scalar("select count(*) from pipeline_run") == 10
    dp.sync(conn, limits=limits).poll(pid)
    dp.sync(conn, limits=limits).poll(pid)
    assert dp.sync_state("air_quality").last_seen_external_id == 20
    # rows that arrive upstream after the first pass (higher ids) are read by the next poll
    conn2 = aq_connector(rows)
    res = dp.sync(conn2, limits=limits).poll(pid)
    assert dp.scalar("select count(*) from pipeline_run") == 24 and res.inserted == 4
    # a late row with an id BELOW the cursor is invisible to keyset polling ...
    late = copy.deepcopy(rows[0])
    late.update(id=11, run_id="00000000-0000-4000-8000-00000000beef")  # id below the cursor (24)
    late["started_at"] = "2026-12-15T10:00:00Z"
    rows_with_late = [r for r in rows if r["id"] != 11] + [late]
    conn3 = aq_connector(rows_with_late)
    dp.sync(conn3, limits=limits).poll(pid)
    assert dp.scalar("select count(*) from pipeline_run where external_run_key like '%beef'") == 0
    # ... and is caught by bounded reconciliation
    res = dp.sync(conn3).reconcile(pid)  # default limits: window fully covered
    assert not res.truncated
    assert dp.scalar("select count(*) from pipeline_run where external_run_key like '%beef'") == 1


def test_unknown_status_is_stored_as_unknown(dp):
    res = dp.sync(mp_connector()).poll(dp.ids["market_pulse"])
    assert res.unknown_status >= 1
    row = dp.q("select raw_status, normalized_status from pipeline_run where external_id = 115")[0]
    assert tuple(row) == ("timeout", "unknown")
    # unknown child statuses for the row missing a source key
    kids = dp.q(
        "select s.key, c.status from pipeline_run_source_result c "
        "join source s on s.id=c.source_id "
        "join pipeline_run r on r.id=c.pipeline_run_id where r.external_id = 120"
    )
    assert {k: v for k, v in kids}["vnindex"] == "unknown"
    assert dp.scalar("select count(*) from pipeline_run where normalized_status='failed'") == 1


def test_late_per_source_update_is_picked_up_by_reconciliation_within_bound(dp):
    pid = dp.ids["air_quality"]
    rows = fixture_rows(AQ)
    dp.sync(aq_connector(rows)).poll(pid)
    parent_before = dp.q("select content_hash, raw_status from pipeline_run where external_id = 6")[
        0
    ]
    # upstream later changes ONLY a per-source value; parent columns are unchanged
    changed = copy.deepcopy(rows)
    changed[5].update(open_meteo_api_calls=999, open_meteo_status="partial_success")
    conn = aq_connector(changed)
    dp.sync(conn).poll(pid)  # poll alone: cursor is past it and it's not open -> not seen
    assert (
        dp.scalar(
            "select c.api_calls from pipeline_run_source_result c join pipeline_run r on "
            "r.id=c.pipeline_run_id join source s on s.id=c.source_id "
            "where r.external_id=6 and s.key='open_meteo_cams'"
        )
        == 126
    )
    res = dp.sync(conn).reconcile(pid)
    assert res.updated == 1
    assert (
        dp.scalar(
            "select c.api_calls from pipeline_run_source_result c join pipeline_run r on "
            "r.id=c.pipeline_run_id join source s on s.id=c.source_id "
            "where r.external_id=6 and s.key='open_meteo_cams'"
        )
        == 999
    )
    parent_after = dp.q("select content_hash, raw_status from pipeline_run where external_id = 6")[
        0
    ]
    assert parent_after.content_hash != parent_before.content_hash  # children are in the hash
    assert dp.sync_state("air_quality").last_reconciliation_at is not None
    # explicit limit: a row older than the window is NOT reconciled (named, tested bound)
    old = copy.deepcopy(changed)
    old[0].update(rows_failed=9)
    far = FIXED_NOW + timedelta(days=30)
    res = dp.sync(aq_connector(old), now=far).reconcile(pid)
    assert (
        res.fetched == 0
        and dp.scalar("select rows_failed from pipeline_run where external_id=1") == 0
    )


def test_open_run_watch_list_follows_run_to_completion(dp):
    pid = dp.ids["air_quality"]
    rows = fixture_rows(AQ)
    conn = aq_connector(rows)
    dp.sync(conn).poll(pid)
    st = dp.sync_state("air_quality")
    assert len(st.open_run_watch_list) == 2  # ids 14 and 24 still running (stuck by the clock)
    assert dp.scalar("select normalized_status from pipeline_run where external_id=14") == "stuck"
    done = copy.deepcopy(rows)
    done[13].update(status="success", ended_at="2026-12-14T13:12:00Z", open_meteo_status="success")
    res = dp.sync(aq_connector(done)).poll(pid)
    assert res.updated == 1
    assert (
        dp.scalar("select normalized_status from pipeline_run where external_id=14") == "succeeded"
    )
    assert len(dp.sync_state("air_quality").open_run_watch_list) == 1


def test_connector_failure_and_recovery_never_touch_pipeline_status(dp):
    pid = dp.ids["market_pulse"]
    conn = mp_connector()
    dp.sync(conn).poll(pid)
    runs_before = dp.run_rows("market_pulse")
    conn.fail_with = ConnectorTransientError("HTTP 503 api_key=notasecret " + "x" * 400)
    conn.fail_times = -1
    for n in (1, 2, 3):
        res = dp.sync(conn).poll(pid)
        assert res.status == "connector_error"
        st = dp.sync_state("market_pulse")
        assert st.connector_health == "error" and st.consecutive_poll_failures == n
        assert st.last_poll_status == "error"
        assert len(st.last_poll_error) <= 200 and "notasecret" not in st.last_poll_error
    assert dp.run_rows("market_pulse") == runs_before  # pipeline data/status untouched
    last_ok = dp.sync_state("market_pulse").last_successful_poll_at
    conn.fail_with = None  # recovery
    res = dp.sync(conn, now=FIXED_NOW + timedelta(hours=2)).poll(pid)
    st = dp.sync_state("market_pulse")
    assert res.status == "ok" and st.connector_health == "ok"
    assert st.consecutive_poll_failures == 0 and st.last_successful_poll_at > last_ok
    assert st.last_poll_error is None


def test_well_formed_failed_run_is_a_pipeline_signal_not_a_connector_error(dp):
    res = dp.sync(mp_connector()).poll(dp.ids["market_pulse"])
    assert dp.scalar("select count(*) from pipeline_run where normalized_status='failed'") == 1
    st = dp.sync_state("market_pulse")
    assert res.status == "ok" and st.connector_health == "ok" and st.consecutive_poll_failures == 0


def test_retry_policy_transient_up_to_three_attempts_auth_not_retried(dp):
    pid = dp.ids["market_pulse"]
    conn = mp_connector()
    conn.fail_with, conn.fail_times = ConnectorTransientError("HTTP 503"), -1
    dp.sync(conn).poll(pid)
    assert [c[0] for c in conn.calls].count("after") == 3
    assert dp.sleeps == [0.5, 1.0]  # exponential backoff between the three attempts
    conn2 = mp_connector()
    conn2.fail_with, conn2.fail_times = ConnectorAuthError("HTTP 401"), -1
    dp.sleeps.clear()
    dp.sync(conn2).poll(pid)
    assert len(conn2.calls) == 1 and dp.sleeps == []
    # transient blip that recovers within the attempt budget is not a connector failure
    conn3 = mp_connector()
    conn3.fail_with, conn3.fail_times = ConnectorTransientError("HTTP 503"), 2
    res = dp.sync(conn3).poll(pid)
    assert res.status == "ok" and dp.sync_state("market_pulse").connector_health == "ok"


def test_retry_total_budget_is_bounded(dp):
    pid = dp.ids["market_pulse"]
    conn = mp_connector()
    conn.fail_with, conn.fail_times = ConnectorTransientError("HTTP 503"), -1
    limits = SyncLimits(backoff_base_seconds=40.0, total_budget_seconds=60.0)
    dp.sync(conn, limits=limits).poll(pid)
    # 40s backoff fits the 60s budget once; the next (80s) would exceed it -> stop after 2 calls
    assert len(conn.calls) == 2


def test_collector_lock_diagnostic_lease_set_during_cycle(dp):
    pid = dp.ids["market_pulse"]
    conn = mp_connector()
    seen = {}

    def peek(kind, target):
        seen["lease"] = dp.sync_state("market_pulse").collector_lock_held_until
        seen["seq"] = dp.sync_state("market_pulse").next_cycle_seq  # committed before the call

    conn.before_call = peek
    dp.sync(conn).poll(pid)
    assert seen["lease"] is not None and seen["seq"] == 2
    assert dp.sync_state("market_pulse").collector_lock_held_until is None


def test_unknown_or_simulated_pipeline_is_skipped(dp):
    import uuid

    res = dp.sync(mp_connector()).poll(uuid.uuid4())
    assert res.status == "skipped_unknown_pipeline"


def test_timestamps_are_tz_aware_utc(dp):
    dp.sync(aq_connector()).poll(dp.ids["air_quality"])
    started = dp.scalar("select started_at from pipeline_run where external_id = 1")
    assert started == datetime(2026, 12, 14, 0, 7, tzinfo=UTC)
