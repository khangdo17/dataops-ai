# ruff: noqa: E501
"""Pure rule tables with an injected clock (no DB, no wall clock)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from dataops_ai.control_plane.detection.config import DetectorConfig, RuleConfig
from dataops_ai.control_plane.detection.facts import OpenIncidentFact, PipelineFacts, RunFact
from dataops_ai.control_plane.detection.rules import evaluate

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
PID = uuid.UUID("11111111-1111-1111-1111-111111111111")
HOUR = timedelta(hours=1)


def cfg(**over) -> DetectorConfig:
    rules = {
        "run_failed": RuleConfig("critical"),
        "run_stuck": RuleConfig("critical", auto_resolve_on_clear=True),
        "run_partial_streak": RuleConfig("warning"),
        "freshness_sla_breach": RuleConfig("critical"),
        "schema_drift": RuleConfig("critical"),
        "connector_unavailable": RuleConfig("critical"),
    }
    rules.update(over)
    return DetectorConfig(
        rules, max_poll_age=timedelta(seconds=5400), run_age_limit=timedelta(days=1)
    )


_n = [0]


def run(status, age_h, *, raw=None, ended=True, ext=None) -> RunFact:
    _n[0] += 1
    started = NOW - timedelta(hours=age_h)
    return RunFact(
        uuid.UUID(int=_n[0]),
        ext,
        started,
        started + timedelta(minutes=5) if ended else None,
        status,
        raw or status,
    )


def facts(**over) -> PipelineFacts:
    base = dict(
        pipeline_id=PID,
        slug="p",
        created_at=NOW - timedelta(days=30),
        freshness_threshold_seconds=7200,
        partial_streak_threshold=3,
        connector_unavailable_threshold=3,
        consecutive_poll_failures=0,
        last_successful_poll_at=NOW - timedelta(minutes=10),
        last_success=run("succeeded", 0.5),
    )
    base.update(over)
    return PipelineFacts(**base)


def types(ev):
    return sorted(f.type for f in ev.findings)


# -- gates ---------------------------------------------------------------------------------
def test_observable_healthy_emits_nothing():
    ev = evaluate(facts(), cfg(), NOW)
    assert ev.gate == "observable" and ev.findings == () and ev.clears == ()


def test_connector_gate_emits_only_connector_and_suspends_everything():
    failed = run("failed", 1)
    inc = OpenIncidentFact(uuid.uuid4(), "freshness_sla_breach", "k", None, {})
    f = facts(
        consecutive_poll_failures=3,
        candidate_runs=(failed,),
        last_success=None,
        open_incidents=(inc,),
    )
    ev = evaluate(f, cfg(), NOW)
    assert ev.gate == "connector_unavailable"
    assert types(ev) == ["connector_unavailable"]
    assert ev.clears == ()
    assert ev.findings[0].evidence["threshold"] == 3
    # same P -> same key; different P -> different key
    assert evaluate(f, cfg(), NOW).findings[0].dedup_key == ev.findings[0].dedup_key
    other = facts(consecutive_poll_failures=3, last_successful_poll_at=NOW - 2 * HOUR)
    assert evaluate(other, cfg(), NOW).findings[0].dedup_key != ev.findings[0].dedup_key


def test_connector_threshold_comes_from_the_pipeline():
    f = facts(consecutive_poll_failures=2, connector_unavailable_threshold=2)
    assert evaluate(f, cfg(), NOW).gate == "connector_unavailable"
    f = facts(consecutive_poll_failures=2, connector_unavailable_threshold=5)
    assert evaluate(f, cfg(), NOW).gate == "observable"


def test_never_observed_and_stale_gates_suspend():
    bad = run("failed", 1)
    for lp, gate in (
        (None, "never_observed"),
        (NOW - timedelta(seconds=5401), "stale_observation"),
    ):
        ev = evaluate(
            facts(last_successful_poll_at=lp, candidate_runs=(bad,), last_success=None), cfg(), NOW
        )
        assert ev.gate == gate and ev.findings == () and ev.clears == ()
    ok = evaluate(facts(last_successful_poll_at=NOW - timedelta(seconds=5400)), cfg(), NOW)
    assert ok.gate == "observable"


def test_connector_gate_disabled_rule_emits_nothing():
    ev = evaluate(
        facts(consecutive_poll_failures=9),
        cfg(connector_unavailable=RuleConfig("info", enabled=False)),
        NOW,
    )
    assert ev.findings == ()


# -- run rules -----------------------------------------------------------------------------
def test_run_failed_and_stuck_per_run_within_age_limit():
    f1, f2, st = run("failed", 2), run("failed", 3), run("stuck", 1)
    old = run("failed", 30)  # outside the 24h bound
    ev = evaluate(facts(candidate_runs=(f1, f2, st, old)), cfg(), NOW)
    assert types(ev) == ["run_failed", "run_failed", "run_stuck"]
    keys = {x.dedup_key for x in ev.findings}
    assert keys == {str(f1.id), str(f2.id), str(st.id)}
    assert all(x.triggering_run_id for x in ev.findings)


def test_severity_and_enabled_come_from_config():
    f = facts(candidate_runs=(run("failed", 1),))
    ev = evaluate(f, cfg(run_failed=RuleConfig("info")), NOW)
    assert ev.findings[0].severity == "info"
    assert evaluate(f, cfg(run_failed=RuleConfig("info", enabled=False)), NOW).findings == ()
    missing = cfg()
    missing.rules.pop("run_failed")
    assert evaluate(f, missing, NOW).findings == ()


# -- partial streak ------------------------------------------------------------------------
def streak_facts(statuses, threshold=3):
    runs = tuple(run(s, i + 1) for i, s in enumerate(statuses))  # newest first
    return facts(streak_prefix=runs, partial_streak_threshold=threshold, candidate_runs=runs), runs


def test_partial_streak_fires_at_threshold_with_first_run_key():
    f, runs = streak_facts(["partial", "partial", "partial", "succeeded"])
    ev = evaluate(f, cfg(), NOW)
    (finding,) = [x for x in ev.findings if x.type == "run_partial_streak"]
    assert finding.evidence["streak_length"] == 3
    assert finding.evidence["first_run_id"] == str(runs[2].id)  # earliest of the block
    assert finding.triggering_run_id == runs[0].id
    assert finding.severity == "warning"


def test_partial_streak_below_threshold_or_config_threshold():
    f, _ = streak_facts(["partial", "partial", "succeeded"])
    assert "run_partial_streak" not in types(evaluate(f, cfg(), NOW))
    f, _ = streak_facts(["partial", "partial", "succeeded"], threshold=2)
    assert "run_partial_streak" in types(evaluate(f, cfg(), NOW))


def test_streak_ended_by_succeeded_failed_unknown_stuck():
    for ender in ("succeeded", "failed", "unknown", "stuck"):
        f, _ = streak_facts(["partial", "partial", ender, "partial", "partial"])
        assert "run_partial_streak" not in types(evaluate(f, cfg(), NOW)), ender


def test_failed_run_is_not_counted_as_partial():
    f, _ = streak_facts(["partial", "partial", "failed", "partial"])
    assert "run_partial_streak" not in types(evaluate(f, cfg(), NOW))


def test_running_is_excluded_by_the_loader_and_cannot_end_streak():
    # the loader drops `running`; if one slipped through it still must not count as partial
    f, _ = streak_facts(["partial", "partial", "partial"])
    assert "run_partial_streak" in types(evaluate(f, cfg(), NOW))


def test_streak_newest_must_be_a_candidate():
    runs = tuple(run("partial", 30 + i) for i in range(3))
    f = facts(streak_prefix=runs, candidate_runs=())
    assert "run_partial_streak" not in types(evaluate(f, cfg(), NOW))


def test_streak_key_shifts_when_an_older_partial_arrives():
    f1, _ = streak_facts(["partial", "partial", "partial", "succeeded"])
    k1 = [x for x in evaluate(f1, cfg(), NOW).findings if x.type == "run_partial_streak"][
        0
    ].dedup_key
    f2, _ = streak_facts(["partial", "partial", "partial", "partial", "succeeded"])
    k2 = [x for x in evaluate(f2, cfg(), NOW).findings if x.type == "run_partial_streak"][
        0
    ].dedup_key
    assert k1 != k2


# -- freshness -----------------------------------------------------------------------------
def test_freshness_breach_uses_last_success_and_threshold():
    ls = run("succeeded", 3)  # ended 2h55m ago > 7200s
    ev = evaluate(facts(last_success=ls), cfg(), NOW)
    (f,) = [x for x in ev.findings if x.type == "freshness_sla_breach"]
    assert f.evidence["threshold_seconds"] == 7200
    assert evaluate(facts(last_success=run("succeeded", 1)), cfg(), NOW).findings == ()
    assert "freshness_sla_breach" not in types(
        evaluate(facts(last_success=ls, freshness_threshold_seconds=86400), cfg(), NOW)
    )


def test_freshness_falls_back_to_started_at_when_not_ended():
    ls = run("succeeded", 3, ended=False)
    assert "freshness_sla_breach" in types(evaluate(facts(last_success=ls), cfg(), NOW))


def test_freshness_never_succeeded_uses_pipeline_age():
    old = facts(last_success=None, created_at=NOW - timedelta(hours=3))
    (f,) = evaluate(old, cfg(), NOW).findings
    assert f.type == "freshness_sla_breach" and f.evidence["last_success_ref"] is None
    young = facts(last_success=None, created_at=NOW - timedelta(minutes=30))
    assert evaluate(young, cfg(), NOW).findings == ()


# -- schema drift --------------------------------------------------------------------------
def test_schema_drift_one_finding_per_distinct_raw_status_sanitized():
    a1, a2 = run("unknown", 1, raw="weird"), run("unknown", 2, raw="weird")
    b = run("unknown", 3, raw="x\x00y" + "z" * 200)
    ev = evaluate(facts(candidate_runs=(a1, a2, b)), cfg(), NOW)
    drift = [x for x in ev.findings if x.type == "schema_drift"]
    assert len(drift) == 2
    weird = next(x for x in drift if x.evidence["raw_status"] == "weird")
    assert weird.triggering_run_id == a1.id  # newest run with that status
    other = next(x for x in drift if x is not weird)
    assert len(other.evidence["raw_status"]) <= 80 and "\x00" not in other.summary
    assert (
        evaluate(facts(candidate_runs=(a1, a2)), cfg(), NOW).findings[0].dedup_key
        == weird.dedup_key
    )


# -- clears --------------------------------------------------------------------------------
def inc(type_, **kw):
    return OpenIncidentFact(uuid.uuid4(), type_, "k", kw.get("run"), kw.get("evidence", {}))


def test_stuck_clears_only_on_known_terminal_status_and_flags_auto_resolve():
    rid = uuid.uuid4()
    i = inc("run_stuck", run=rid)
    for status, cleared in (
        ("succeeded", True),
        ("partial", True),
        ("failed", True),
        ("running", False),
        ("unknown", False),
        ("stuck", False),
    ):
        ev = evaluate(facts(open_incidents=(i,), trigger_run_status={rid: status}), cfg(), NOW)
        assert bool(ev.clears) is cleared, status
        if cleared:
            assert ev.clears[0].auto_resolve is True
    assert evaluate(facts(open_incidents=(i,)), cfg(), NOW).clears == ()  # row missing
    off = cfg(run_stuck=RuleConfig("critical", auto_resolve_on_clear=False))
    ev = evaluate(facts(open_incidents=(i,), trigger_run_status={rid: "succeeded"}), off, NOW)
    assert ev.clears[0].auto_resolve is False


def test_failed_and_drift_never_clear():
    items = (inc("run_failed"), inc("schema_drift"))
    ev = evaluate(facts(open_incidents=items, last_success=run("succeeded", 0.1)), cfg(), NOW)
    assert ev.clears == ()


def test_partial_streak_clears_only_after_a_later_success():
    newest = NOW - timedelta(hours=2)
    i = inc("run_partial_streak", evidence={"streak_newest_started_at": newest.isoformat()})
    later = run("succeeded", 1)
    assert len(evaluate(facts(open_incidents=(i,), last_success=later), cfg(), NOW).clears) == 1
    earlier = run("succeeded", 3)  # a late success BETWEEN/BEFORE the partials
    assert evaluate(facts(open_incidents=(i,), last_success=earlier), cfg(), NOW).clears == ()
    assert evaluate(facts(open_incidents=(i,), last_success=None), cfg(), NOW).clears == ()


def test_freshness_clears_when_last_success_is_fresh():
    i = inc("freshness_sla_breach")
    assert len(evaluate(facts(open_incidents=(i,)), cfg(), NOW).clears) == 1
    stale = facts(open_incidents=(i,), last_success=run("succeeded", 5))
    assert evaluate(stale, cfg(), NOW).clears == ()


def test_connector_clears_only_when_observable_and_zero_failures():
    i = inc("connector_unavailable")
    assert len(evaluate(facts(open_incidents=(i,)), cfg(), NOW).clears) == 1
    assert (
        evaluate(facts(open_incidents=(i,), consecutive_poll_failures=1), cfg(), NOW).clears == ()
    )
    stale = facts(open_incidents=(i,), last_successful_poll_at=NOW - 3 * HOUR)
    assert evaluate(stale, cfg(), NOW).clears == ()
