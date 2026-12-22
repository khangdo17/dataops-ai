# ruff: noqa: E501
"""Detector + lifecycle against real PostgreSQL: dedup, reopen vs new, clears, suspension,
late metadata, repeated ticks, atomicity. Synthetic rows only; the clock is injected."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import text

from dataops_ai.control_plane.detection import runner
from dataops_ai.control_plane.incidents import lifecycle, service
from tests.integration.control_plane.conftest import NOW, OPERATOR


def kinds(cp, slug="air_quality"):
    return sorted(r[1] for r in cp.incidents(slug))


def test_healthy(cp):
    s = cp.tick()
    assert s.pipelines_evaluated == 2 and cp.totals() == (0, 0)


def test_run_failed_created_once_and_replays_are_noops(cp):
    rid = cp.run("failed", 2)
    s = cp.tick()
    assert s.counts.created == 1
    (inc,) = cp.incidents()
    assert inc[1] == "run_failed" and inc[2] == "detected" and inc[4] == "critical"
    assert cp.events(inc[0]) == ["detected"]
    before = cp.totals()
    for _ in range(5):
        t = cp.tick()
        assert t.counts.created == 0 and t.counts.reopened == 0 and t.counts.extended == 0
    assert cp.totals() == before
    assert cp.scalar("select triggering_pipeline_run_id from incident") == rid
    cp.check_invariants()


def test_severity_and_enabled_come_from_config_rows(cp):
    cp.q("update detection_rule_config set severity='info' where rule_type='run_failed'")
    cp.run("failed", 2)
    cp.tick()
    assert cp.incidents()[0][4] == "info"
    cp.q("update detection_rule_config set enabled=false where rule_type='run_failed'")
    cp.run("failed", 3)
    cp.tick()
    assert len(cp.incidents()) == 1  # disabled rule emitted nothing


def test_stuck_auto_resolves_on_known_terminal_status_only(cp):
    rid = cp.run("stuck", 2, ended=False)
    cp.tick()
    (inc,) = cp.incidents(type_="run_stuck")
    cp.set_status(rid, "unknown")  # unknown is not evidence
    s = cp.tick()
    assert s.counts.cleared == 0 and cp.incidents(type_="run_stuck")[0][2] == "detected"
    cp.set_status(rid, "succeeded")
    s = cp.tick()
    assert s.counts.cleared == 1 and s.counts.auto_resolved == 1
    (inc,) = cp.incidents(type_="run_stuck")
    assert inc[2] == "resolved" and inc[3] == "resolved"
    assert cp.events(inc[0]) == ["detected", "condition_cleared", "resolved"]
    ev = cp.q("select actor, detail from incident_event where event_type='resolved'")[0]
    assert ev[0] == "system"
    assert ev[1]["automatic"] is True and ev[1]["resolution_method"] == "system_detected_recovery"
    assert cp.scalar("select resolved_at from incident where type='run_stuck'") == NOW
    n = cp.totals()
    cp.tick()
    assert cp.totals() == n
    cp.check_invariants()


def test_stuck_then_failed_is_clear_plus_independent_run_failed(cp):
    rid = cp.run("stuck", 2, ended=False)
    cp.tick()
    cp.set_status(rid, "failed")
    cp.tick()
    by_type = {r[1]: r for r in cp.incidents()}
    assert by_type["run_stuck"][2] == "resolved"
    assert by_type["run_failed"][2] == "detected"
    assert by_type["run_stuck"][5] == by_type["run_failed"][5] == str(rid)  # separate rows
    cp.check_invariants()


def test_auto_resolve_disabled_keeps_state_and_enables_system_resolve(cp):
    cp.q("update detection_rule_config set auto_resolve_on_clear=false where rule_type='run_stuck'")
    rid = cp.run("stuck", 2, ended=False)
    cp.tick()
    (inc,) = cp.incidents()
    with cp.factory() as s, pytest.raises(service.TransitionConflict) as e:
        service.resolve(s, inc[0], OPERATOR, NOW, resolution_method="system_detected_recovery")
    assert e.value.code == "CONDITION_NOT_CLEARED"
    cp.set_status(rid, "succeeded")
    s = cp.tick()
    assert s.counts.cleared == 1 and s.counts.auto_resolved == 0
    (inc,) = cp.incidents()
    assert inc[2] == "detected" and inc[6] is not None
    with cp.factory() as s, s.begin():
        service.resolve(s, inc[0], OPERATOR, NOW, resolution_method="system_detected_recovery")
    assert cp.incidents()[0][2] == "resolved"


def test_other_types_never_auto_resolve_but_clear(cp):
    cp.q("delete from pipeline_run")
    cp.tick()
    # never succeeded and pipeline older than threshold -> freshness breach
    assert kinds(cp) == ["freshness_sla_breach"]
    cp.fresh_success()
    s = cp.tick()
    (inc,) = cp.incidents()
    assert s.counts.cleared == 1 and s.counts.auto_resolved == 0
    assert inc[2] == "detected" and inc[6] is not None


def test_detector_never_reopens_run_triggered_types(cp):
    rid = cp.run("stuck", 2, ended=False)
    cp.tick()
    cp.set_status(rid, "succeeded")
    cp.tick()  # cleared + auto-resolved
    cp.set_status(rid, "stuck")  # same run stuck again, same key
    s = cp.tick()
    assert s.counts.reopened == 0 and s.counts.created == 0
    (inc,) = cp.incidents(type_="run_stuck")
    assert inc[2] == "resolved"
    assert cp.events(inc[0]) == ["detected", "condition_cleared", "resolved"]
    cp.check_invariants()


def test_closed_run_failed_stays_closed_but_closed_while_breached_freshness_reopens(cp):
    cp.run("failed", 1)
    cp.q(
        "delete from pipeline_run where normalized_status='succeeded' and pipeline_id=:p",
        p=cp.ids["air_quality"],
    )
    cp.tick()
    failed = cp.incidents(type_="run_failed")[0][0]
    fresh = cp.incidents(type_="freshness_sla_breach")[0][0]
    with cp.factory() as s, s.begin():
        service.close_no_action(s, failed, OPERATOR, NOW, reason="known")
        service.close_no_action(s, fresh, OPERATOR, NOW, reason="known")
    for _ in range(3):
        cp.tick()
    st = {r[1]: r[2] for r in cp.incidents()}
    assert st["run_failed"] == "closed_no_action"  # no-op every tick
    assert st["freshness_sla_breach"] == "reopened"  # recurrence of the same problem
    # intended loop: closing it again while still breached is reopened on the next tick
    with cp.factory() as s, s.begin():
        service.close_no_action(s, fresh, OPERATOR, NOW, reason="again")
    cp.tick()
    assert {r[1]: r[2] for r in cp.incidents()}["freshness_sla_breach"] == "reopened"
    assert cp.events(fresh).count("reopened") == 2
    assert len(cp.incidents(type_="freshness_sla_breach")) == 1
    cp.check_invariants()


def test_partial_streak_extends_on_shifted_boundary_not_duplicates(cp):
    cp.quiet_freshness()
    for h in (3, 2, 1):
        cp.run("partial", h, ext=100 - h)
    cp.tick()
    (inc,) = cp.incidents(type_="run_partial_streak")
    assert inc[4] == "warning" and inc[7]["streak_length"] == 3
    cp.run("partial", 4)  # late, older partial: streak start shifts
    s = cp.tick()
    assert s.counts.extended == 1 and s.counts.created == 0
    assert len(cp.incidents(type_="run_partial_streak")) == 1
    assert cp.events(inc[0]) == ["detected", "episode_extended"]
    n = cp.totals()
    cp.tick()
    assert cp.totals() == n  # same new key already recorded in evidence.known_keys
    cp.check_invariants()


def test_late_success_between_partials_does_not_clear(cp):
    cp.quiet_freshness()
    for h in (4, 3, 2):
        cp.run("partial", h)
    cp.tick()
    (inc,) = cp.incidents(type_="run_partial_streak")
    cp.run("succeeded", 2.5)  # late row between partials
    s = cp.tick()
    assert s.counts.cleared == 0
    assert cp.incidents(type_="run_partial_streak")[0][6] is None
    cp.run("succeeded", 1)  # genuinely newer success
    s = cp.tick()
    assert s.counts.cleared == 1
    assert cp.events(inc[0]) == ["detected", "condition_cleared"]
    cp.check_invariants()


def test_streak_ended_by_failed_is_not_recovery(cp):
    cp.quiet_freshness()
    for h in (4, 3, 2):
        cp.run("partial", h)
    cp.tick()
    cp.run("failed", 1)
    s = cp.tick()
    assert s.counts.cleared == 0
    inc = cp.incidents(type_="run_partial_streak")[0]
    assert inc[6] is None
    assert len(cp.incidents(type_="run_failed")) == 1


def test_late_failed_run_creates_exactly_one_incident(cp):
    cp.tick()
    cp.tick()
    cp.run("failed", 5)  # arrives after earlier ticks, inside the age bound
    for _ in range(3):
        cp.tick()
    assert kinds(cp) == ["run_failed"]
    cp.run("failed", 30)  # beyond run_age_limit: ignored
    cp.tick()
    assert kinds(cp) == ["run_failed"]


def test_schema_drift_one_per_distinct_raw_status(cp):
    cp.run("unknown", 1, raw="weird")
    cp.run("unknown", 2, raw="weird")
    cp.run("unknown", 3, raw="other")
    cp.tick()
    assert kinds(cp) == ["schema_drift", "schema_drift"]
    cp.tick()
    assert len(cp.incidents()) == 2


def test_connector_failure_suspends_and_recovery_clears(cp):
    cp.q("delete from pipeline_run")
    cp.run("failed", 2)
    cp.tick()  # failed -> run_failed, stale success absent -> freshness too
    open_before = {r[0]: r for r in cp.incidents()}
    assert {"run_failed", "freshness_sla_breach"} == {r[1] for r in open_before.values()}
    ev_before = {i: cp.events(i) for i in open_before}
    # connector goes down; meanwhile a fresh success + new failure land in the data
    cp.poll(failures=3)
    cp.fresh_success()
    cp.run("failed", 1)
    s = cp.tick()
    assert s.suspended_connector == 1
    now_rows = {r[0]: r for r in cp.incidents()}
    new = [r for i, r in now_rows.items() if i not in open_before]
    assert [r[1] for r in new] == ["connector_unavailable"]  # raised alone
    for i in open_before:  # untouched: no clear, no event
        assert cp.events(i) == ev_before[i] and now_rows[i][6] is None
    cp.tick()
    assert len(cp.incidents()) == 3
    # stale polling while failures cleared is also suspended
    cp.poll(failures=0, last_ok=NOW - timedelta(hours=3))
    s = cp.tick()
    assert s.suspended_stale == 1
    assert all(r[6] is None for r in cp.incidents())
    # recovery
    cp.poll(failures=0, last_ok=NOW - timedelta(minutes=1))
    s = cp.tick()
    by = {r[1]: r for r in cp.incidents()}
    assert by["connector_unavailable"][6] is not None
    assert by["freshness_sla_breach"][6] is not None  # a fresh success is now observable
    assert by["run_failed"][6] is None  # never cleared by the system
    assert len(by) == 3 or len(cp.incidents()) == 4
    cp.check_invariants()


def test_never_observed_suspends(cp):
    cp.run("failed", 1)
    cp.poll(last_ok=None)
    s = cp.tick()
    assert s.suspended_never_observed == 1 and cp.totals() == (0, 0)


def test_episode_unique_index_and_recurred_after_clear(cp):
    cp.q("delete from pipeline_run")
    cp.tick()
    (inc,) = cp.incidents()
    cp.fresh_success()
    cp.tick()  # cleared
    assert cp.incidents()[0][6] is not None
    # new episode: new key (new last success) breaches again -> a second row, slot is free
    cp.q("update pipeline_run set started_at=:s, ended_at=:s", s=NOW - timedelta(hours=5))
    cp.tick()
    rows = cp.incidents(type_="freshness_sla_breach")
    assert len(rows) == 2 and {r[0] for r in rows} != {inc[0]}
    cp.check_invariants()


def test_condition_recurred_on_non_terminal_cleared_incident(cp):
    rid = cp.run("stuck", 2, ended=False)
    cp.q("update detection_rule_config set auto_resolve_on_clear=false where rule_type='run_stuck'")
    cp.tick()
    cp.set_status(rid, "succeeded")
    cp.tick()
    cp.set_status(rid, "stuck")
    s = cp.tick()
    assert s.counts.recurred == 1
    (inc,) = cp.incidents()
    assert inc[6] is None
    assert cp.events(inc[0]) == ["detected", "condition_cleared", "condition_recurred"]


def test_simulated_pipelines_are_never_evaluated(cp):
    cp.q(
        "insert into pipeline (slug, display_name, declared_schedule,"
        " declared_schedule_interval_seconds, job_timeout_seconds, has_run_id_correlator,"
        " freshness_threshold_seconds, is_simulated) values"
        " ('sim_x', 'x', 'cron', 60, 60, false, 100, true)"
    )
    s = cp.tick()
    assert s.pipelines_evaluated == 2 and cp.totals() == (0, 0)


# -- atomicity -------------------------------------------------------------------------------
def test_fault_between_state_and_event_rolls_back_detector_tx(cp, monkeypatch):
    rid = cp.run("stuck", 2, ended=False)
    cp.tick()
    cp.set_status(rid, "succeeded")
    real = lifecycle.event

    def boom(session, incident, **kw):
        if kw["event_type"] == "resolved":
            raise RuntimeError("injected")
        return real(session, incident, **kw)

    monkeypatch.setattr(lifecycle, "event", boom)
    s = cp.tick()
    assert s.pipelines_failed == 1
    (inc,) = cp.incidents()
    # both the clear (state+event) and the resolve rolled back together
    assert inc[2] == "detected" and inc[6] is None
    assert cp.events(inc[0]) == ["detected"]
    monkeypatch.setattr(lifecycle, "event", real)
    cp.tick()
    assert cp.incidents()[0][2] == "resolved"
    cp.check_invariants()


def test_fault_in_service_event_write_leaves_state_unchanged(cp, monkeypatch):
    cp.run("failed", 2)
    cp.tick()
    (inc,) = cp.incidents()

    def boom(*a, **k):
        raise RuntimeError("injected")

    monkeypatch.setattr(lifecycle.repo, "add_event", boom)
    with cp.factory() as s, pytest.raises(RuntimeError):
        try:
            service.acknowledge(s, inc[0], OPERATOR, NOW)
            s.commit()
        except BaseException:
            s.rollback()
            raise
    row = cp.q("select status, acknowledged_at from incident")[0]
    assert tuple(row) == ("open", None)


def test_commit_without_event_is_rejected_by_database(cp):
    cp.run("failed", 2)
    cp.tick()
    (inc,) = cp.incidents()
    with cp.factory() as s, pytest.raises(Exception, match="without an incident_event"):
        s.execute(
            text(
                "update incident set acknowledged_by=:o, acknowledged_at=now(),"
                " status='acknowledged' where id=:i"
            ),
            {"o": OPERATOR, "i": inc[0]},
        )
        s.commit()


# -- job -------------------------------------------------------------------------------------
def test_job_registered_and_honors_collection_flag(cp):
    from dataops_ai.api.config import DatabaseSettings
    from dataops_ai.jobs.registry import JOBS
    from dataops_ai.jobs.runner import run_job

    spec = JOBS["detect-incidents"]
    assert spec.interval_minutes == 30
    cp.run("failed", 2)
    off = DatabaseSettings(database_url=cp.url, collection_enabled=False)
    res = run_job("detect-incidents", cp.engine, cp.factory, off)
    assert res.status == "ok" and res.detail == {"skipped_disabled": 1}
    assert cp.totals() == (0, 0)


def test_job_isolates_pipeline_failures_and_reports_failed(cp, monkeypatch):
    from dataops_ai.api.config import DatabaseSettings
    from dataops_ai.jobs.runner import run_job

    real = runner.detect_pipeline
    bad = cp.ids["air_quality"]
    attempted = []

    def flaky(factory, pid, cfg, now):
        attempted.append(pid)
        if pid == bad:
            raise RuntimeError("injected")
        return real(factory, pid, cfg, now)

    monkeypatch.setattr(runner, "detect_pipeline", flaky)
    on = DatabaseSettings(database_url=cp.url, collection_enabled=True)
    res = run_job("detect-incidents", cp.engine, cp.factory, on)
    assert res.status == "failed"
    assert set(attempted) == set(cp.ids.values())  # the other pipeline was still attempted


def test_partial_streak_and_schema_drift_reopen_when_closed_while_persisting(cp):
    cp.quiet_freshness()
    for h in (3, 2, 1):
        cp.run("partial", h)
    cp.run("unknown", 4, raw="weird")
    cp.tick()
    streak = cp.incidents(type_="run_partial_streak")[0][0]
    drift = cp.incidents(type_="schema_drift")[0][0]
    with cp.factory() as s, s.begin():
        service.close_no_action(s, streak, OPERATOR, NOW)
        service.resolve(
            s, drift, OPERATOR, NOW, resolution_method="manual_override", resolution_reason="ok"
        )
    s = cp.tick()
    assert s.counts.reopened == 2
    assert cp.incidents(type_="run_partial_streak")[0][2] == "reopened"
    assert cp.incidents(type_="schema_drift")[0][2] == "reopened"
    n = cp.totals()
    cp.tick()
    assert cp.totals() == n
    cp.check_invariants()
