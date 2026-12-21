# ruff: noqa: E501
"""Operator transitions (contract section 5) against real PostgreSQL."""

from __future__ import annotations

import pytest

from dataops_ai.control_plane.incidents import service
from tests.integration.control_plane.conftest import NOW, OPERATOR, OPERATOR_B


@pytest.fixture
def inc(cp):
    cp.run("failed", 2)
    cp.tick()
    return cp, cp.incidents()[0][0]


def do(cp, fn, *a, **k):
    with cp.factory() as s, s.begin():
        return fn(s, *a, **k)


def state(cp, iid):
    return tuple(
        cp.q("select lifecycle_state, status, acknowledged_by from incident where id=:i", i=iid)[0]
    )


def code(exc_info):
    return exc_info.value.code


def test_not_found(cp):
    import uuid

    with pytest.raises(service.IncidentNotFound):
        do(cp, service.acknowledge, uuid.uuid4(), OPERATOR, NOW)


def test_acknowledge_unacknowledge_and_conflicts(inc):
    cp, iid = inc
    do(cp, service.acknowledge, iid, OPERATOR, NOW)
    assert state(cp, iid) == ("detected", "acknowledged", OPERATOR)  # lifecycle unchanged
    with pytest.raises(service.TransitionConflict) as e:
        do(cp, service.acknowledge, iid, OPERATOR_B, NOW)
    assert code(e) == "ALREADY_ACKNOWLEDGED"
    do(cp, service.unacknowledge, iid, OPERATOR_B, NOW)
    assert state(cp, iid) == ("detected", "open", None)
    with pytest.raises(service.TransitionConflict) as e:
        do(cp, service.unacknowledge, iid, OPERATOR, NOW)
    assert code(e) == "INCIDENT_STATE_CONFLICT"
    assert cp.events(iid) == ["detected", "acknowledged", "unacknowledged"]
    assert (
        cp.q("select actor from incident_event where event_type='acknowledged'")[0][0]
        == f"human:{OPERATOR}"
    )


def test_comment_never_changes_state(inc):
    cp, iid = inc
    do(cp, service.add_comment, iid, OPERATOR, NOW, text=" hello ")
    assert state(cp, iid)[:2] == ("detected", "open")
    assert cp.q("select detail from incident_event where event_type='comment'")[0][0] == {
        "text": "hello"
    }
    for bad, c in (("  ", "COMMENT_REQUIRED"), ("x" * 2001, "COMMENT_TOO_LONG")):
        with pytest.raises(service.ValidationFailed) as e:
            do(cp, service.add_comment, iid, OPERATOR, NOW, text=bad)
        assert code(e) == c
    do(cp, service.close_no_action, iid, OPERATOR, NOW)
    do(cp, service.add_comment, iid, OPERATOR, NOW, text="after close")  # any state


def test_resolve_manual_override_rules(inc):
    cp, iid = inc
    with pytest.raises(service.ValidationFailed) as e:
        do(
            cp,
            service.resolve,
            iid,
            OPERATOR,
            NOW,
            resolution_method="manual_override",
            resolution_reason=" ",
        )
    assert code(e) == "RESOLUTION_REASON_REQUIRED"
    with pytest.raises(service.ValidationFailed):
        do(
            cp,
            service.resolve,
            iid,
            OPERATOR,
            NOW,
            resolution_method="manual_override",
            resolution_reason="x" * 1001,
        )
    with pytest.raises(service.TransitionConflict) as e:
        do(cp, service.resolve, iid, OPERATOR, NOW, resolution_method="automated_revalidation")
    assert code(e) == "RESOLUTION_METHOD_UNAVAILABLE"
    with pytest.raises(service.TransitionConflict) as e:
        do(cp, service.resolve, iid, OPERATOR, NOW, resolution_method="system_detected_recovery")
    assert code(e) == "CONDITION_NOT_CLEARED"
    assert state(cp, iid)[0] == "detected"
    do(cp, service.acknowledge, iid, OPERATOR, NOW)
    do(
        cp,
        service.resolve,
        iid,
        OPERATOR,
        NOW,
        resolution_method="manual_override",
        resolution_reason="fixed upstream",
    )
    assert state(cp, iid)[:2] == ("resolved", "resolved")
    ev = cp.q("select detail, actor from incident_event where event_type='resolved'")[0]
    assert ev[0]["resolution_method"] == "manual_override" and ev[0]["automatic"] is False
    assert ev[0]["resolution_reason"] == "fixed upstream" and ev[1] == f"human:{OPERATOR}"
    with pytest.raises(service.TransitionConflict) as e:  # terminal
        do(
            cp,
            service.resolve,
            iid,
            OPERATOR,
            NOW,
            resolution_method="manual_override",
            resolution_reason="again",
        )
    assert code(e) == "INCIDENT_STATE_CONFLICT"
    for fn in (service.acknowledge, service.unacknowledge, service.close_no_action):
        with pytest.raises(service.TransitionConflict) as e:
            do(cp, fn, iid, OPERATOR, NOW)
        assert code(e) == "INCIDENT_STATE_CONFLICT"
    cp.check_invariants()


def test_close_reopen_cycle_clears_flags(inc):
    cp, iid = inc
    do(cp, service.acknowledge, iid, OPERATOR, NOW)
    do(cp, service.close_no_action, iid, OPERATOR, NOW, reason="false positive")
    assert state(cp, iid)[:2] == ("closed_no_action", "resolved")
    assert cp.scalar("select resolved_at from incident") == NOW
    with pytest.raises(service.TransitionConflict):
        do(cp, service.close_no_action, iid, OPERATOR, NOW)
    do(cp, service.reopen, iid, OPERATOR_B, NOW, reason="still broken")
    assert state(cp, iid) == ("reopened", "open", None)
    assert cp.scalar("select resolved_at from incident") is None
    with pytest.raises(service.TransitionConflict) as e:
        do(cp, service.reopen, iid, OPERATOR, NOW)
    assert code(e) == "INCIDENT_STATE_CONFLICT"
    # reopened is acknowledgeable and resolvable like detected
    do(cp, service.acknowledge, iid, OPERATOR, NOW)
    do(
        cp,
        service.resolve,
        iid,
        OPERATOR,
        NOW,
        resolution_method="manual_override",
        resolution_reason="ok",
    )
    assert cp.events(iid) == [
        "detected",
        "acknowledged",
        "closed_no_action",
        "reopened",
        "acknowledged",
        "resolved",
    ]
    cp.check_invariants()


def test_reopen_refused_when_another_open_episode_holds_the_slot(cp):
    cp.q("delete from pipeline_run where pipeline_id=:p", p=cp.ids["air_quality"])
    cp.tick()
    (first,) = cp.incidents(type_="freshness_sla_breach")
    do(cp, service.close_no_action, first[0], OPERATOR, NOW)
    # force a second open episode row via a new last-success then stale again
    cp.run("succeeded", 6)
    cp.tick()
    rows = cp.incidents(type_="freshness_sla_breach")
    assert len(rows) == 2
    with pytest.raises(service.TransitionConflict) as e:
        do(cp, service.reopen, first[0], OPERATOR, NOW)
    assert code(e) == "INCIDENT_STATE_CONFLICT"
    cp.check_invariants()


def test_timeline_keyset_on_seq_covers_same_transaction_events(inc):
    from dataops_ai.data_plane.repository import incidents as repo

    cp, iid = inc
    do(cp, service.add_comment, iid, OPERATOR, NOW, text="one")
    do(cp, service.add_comment, iid, OPERATOR, NOW, text="two")
    with cp.factory() as s:
        first = repo.list_events(s, iid, None, 2)
        rest = repo.list_events(s, iid, first[-1].seq, 10)
    assert [e.event_type for e in first + rest] == ["detected", "comment", "comment"]
    seqs = [e.seq for e in first + rest]
    assert seqs == sorted(seqs) and len(set(seqs)) == 3
    assert len({e.occurred_at for e in first[1:] + rest}) == 1  # identical timestamps, distinct seq
