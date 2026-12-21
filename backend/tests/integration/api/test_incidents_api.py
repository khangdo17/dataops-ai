"""Phase 3 incident API against real Postgres (docs/PHASE3_CONTRACT.md sections 6 and 8)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from dataops_ai.api.routers.common import get_now
from dataops_ai.data_plane.models import Incident, Pipeline, PipelineRun, SyncState
from dataops_ai.data_plane.repository.incidents import add_event
from tests.integration.conftest import bearer, login

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
BASE = "/api/v1"


@pytest.fixture(autouse=True)
def fixed_clock(app):
    """Deterministic clock that advances one second per request (stable event ordering)."""
    ticks = iter(range(1, 10_000))
    app.dependency_overrides[get_now] = lambda: NOW + timedelta(seconds=next(ticks))


@pytest.fixture
def pipes(db):
    out = {}
    for slug in ("market_pulse", "air_quality"):
        p = Pipeline(
            slug=slug,
            display_name=slug,
            repo_url=f"https://example.invalid/{slug}",
            supabase_project_ref=f"unconfigured-{slug}",
            run_metadata_table="t",
            declared_schedule="cron: 7 * * * *",
            declared_schedule_interval_seconds=900,
            job_timeout_seconds=300,
            has_run_id_correlator=False,
            freshness_threshold_seconds=4500,
        )
        db.add(p)
        db.flush()
        out[slug] = p
    db.commit()
    return out


def mk_incident(db, pipeline, *, type="run_failed", severity="critical", minutes_ago=0, **over):
    inc = Incident(
        pipeline_id=pipeline.id,
        type=type,
        dedup_key=str(uuid.uuid4()),
        severity=severity,
        status=over.pop("status", "open"),
        lifecycle_state=over.pop("lifecycle_state", "detected"),
        detected_at=NOW - timedelta(minutes=minutes_ago),
        summary=over.pop("summary", "something broke"),
        evidence=over.pop("evidence", {"threshold_seconds": 900}),
        **over,
    )
    db.add(inc)
    db.flush()
    add_event(
        db, inc, actor="system", event_type="detected", now=inc.detected_at, to_state="detected"
    )
    db.commit()
    return inc


def auth(client, make_operator, role):
    make_operator(email=f"{role}@example.test", role=role)
    return bearer(login(client, email=f"{role}@example.test"))


@pytest.fixture
def viewer(client, make_operator):
    return auth(client, make_operator, "viewer")


@pytest.fixture
def operator(client, make_operator):
    return auth(client, make_operator, "operator")


GET_PATHS = ["/incidents", f"/incidents/{uuid.uuid4()}", f"/incidents/{uuid.uuid4()}/timeline"]
POST_PATHS = ["comments", "acknowledge", "unacknowledge", "resolve", "close-no-action", "reopen"]


@pytest.mark.parametrize("path", GET_PATHS)
def test_reads_require_authentication(client, path):
    r = client.get(BASE + path)
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_TOKEN_MISSING"


@pytest.mark.parametrize("action", POST_PATHS)
def test_writes_require_authentication(client, action):
    assert client.post(f"{BASE}/incidents/{uuid.uuid4()}/{action}", json={}).status_code == 401


@pytest.mark.parametrize("action", POST_PATHS)
def test_viewer_cannot_write(client, pipes, db, viewer, action):
    inc = mk_incident(db, pipes["market_pulse"])
    body = {"text": "x"} if action == "comments" else {"resolution_method": "manual_override"}
    r = client.post(f"{BASE}/incidents/{inc.id}/{action}", json=body, headers=viewer)
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN"


def test_viewer_reads_and_sees_no_allowed_actions_and_no_dedup_key(client, pipes, db, viewer):
    inc = mk_incident(db, pipes["market_pulse"])
    lst = client.get(f"{BASE}/incidents", headers=viewer)
    assert lst.status_code == 200
    item = lst.json()["items"][0]
    assert item["id"] == str(inc.id) and item["pipeline_slug"] == "market_pulse"
    assert item["allowed_actions"] == []
    one = client.get(f"{BASE}/incidents/{inc.id}", headers=viewer)
    tl = client.get(f"{BASE}/incidents/{inc.id}/timeline", headers=viewer)
    for resp in (lst, one, tl):
        assert "dedup_key" not in resp.text
        assert inc.dedup_key not in resp.text


def test_allowed_actions_follow_state_for_operators(client, pipes, db, operator):
    a = mk_incident(db, pipes["market_pulse"])
    t = mk_incident(
        db,
        pipes["market_pulse"],
        lifecycle_state="resolved",
        status="resolved",
        resolved_at=NOW,
    )
    got = client.get(f"{BASE}/incidents/{a.id}", headers=operator).json()["allowed_actions"]
    assert set(got) == {"comment", "acknowledge", "resolve", "close_no_action"}
    got = client.get(f"{BASE}/incidents/{t.id}", headers=operator).json()["allowed_actions"]
    assert set(got) == {"comment", "reopen"}


def test_filters_and_open_only(client, pipes, db, viewer):
    mk_incident(db, pipes["market_pulse"], type="run_failed", severity="critical")
    mk_incident(db, pipes["market_pulse"], type="run_stuck", severity="warning")
    mk_incident(
        db,
        pipes["air_quality"],
        type="schema_drift",
        lifecycle_state="closed_no_action",
        status="resolved",
        resolved_at=NOW,
    )

    def q(**p):
        r = client.get(f"{BASE}/incidents", params=p, headers=viewer)
        assert r.status_code == 200
        return [i["type"] for i in r.json()["items"]]

    assert sorted(q()) == ["run_failed", "run_stuck", "schema_drift"]
    assert sorted(q(open_only="true")) == ["run_failed", "run_stuck"]
    assert q(severity="warning") == ["run_stuck"]
    assert q(type="schema_drift") == ["schema_drift"]
    assert q(lifecycle_state="closed_no_action") == ["schema_drift"]
    assert q(status="resolved") == ["schema_drift"]
    assert q(pipeline_id=str(pipes["air_quality"].id)) == ["schema_drift"]


@pytest.mark.parametrize(
    "params", [{"severity": "huge"}, {"status": "bogus"}, {"limit": 0}, {"limit": 101}]
)
def test_bad_filters_are_422(client, viewer, params):
    r = client.get(f"{BASE}/incidents", params=params, headers=viewer)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_invalid_cursor_is_422(client, viewer):
    r = client.get(f"{BASE}/incidents", params={"cursor": "garbage"}, headers=viewer)
    assert r.status_code == 422


def test_keyset_pagination_newest_first_no_duplicates(client, pipes, db, viewer):
    ids = [str(mk_incident(db, pipes["market_pulse"], minutes_ago=m).id) for m in (5, 4, 3, 2, 1)]
    seen, cursor = [], None
    for _ in range(5):
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        body = client.get(f"{BASE}/incidents", params=params, headers=viewer).json()
        seen += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == list(reversed(ids))


def test_malformed_and_unknown_ids(client, viewer):
    assert client.get(f"{BASE}/incidents/not-a-uuid", headers=viewer).status_code == 422
    for path in (f"/incidents/{uuid.uuid4()}", f"/incidents/{uuid.uuid4()}/timeline"):
        r = client.get(BASE + path, headers=viewer)
        assert r.status_code == 404 and r.json()["error"]["code"] == "INCIDENT_NOT_FOUND"


def test_unknown_incident_write_is_404(client, operator):
    r = client.post(f"{BASE}/incidents/{uuid.uuid4()}/acknowledge", json={}, headers=operator)
    assert r.status_code == 404 and r.json()["error"]["code"] == "INCIDENT_NOT_FOUND"


def test_evidence_and_trigger_run_are_returned(client, pipes, db, viewer):
    run = PipelineRun(
        pipeline_id=pipes["market_pulse"].id,
        external_run_key="r1",
        started_at=NOW,
        raw_status="failed",
        normalized_status="failed",
        source_payload={},
        content_hash="h",
    )
    db.add(run)
    db.flush()
    inc = mk_incident(
        db,
        pipes["market_pulse"],
        triggering_pipeline_run_id=run.id,
        evidence={"observed": 3, "threshold": 2},
    )
    body = client.get(f"{BASE}/incidents/{inc.id}", headers=viewer).json()
    assert body["evidence"] == {"observed": 3, "threshold": 2}
    assert body["triggering_pipeline_run_id"] == str(run.id)


def test_acknowledge_unacknowledge_and_conflicts(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"])
    url = f"{BASE}/incidents/{inc.id}"
    r = client.post(f"{url}/acknowledge", json={}, headers=operator)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "acknowledged" and body["lifecycle_state"] == "detected"
    assert body["acknowledged_by_id"] and "unacknowledge" in body["allowed_actions"]
    r = client.post(f"{url}/acknowledge", json={}, headers=operator)
    assert r.status_code == 409 and r.json()["error"]["code"] == "ALREADY_ACKNOWLEDGED"
    assert r.json()["error"]["message"]
    assert client.post(f"{url}/unacknowledge", json={}, headers=operator).json()["status"] == "open"
    r = client.post(f"{url}/unacknowledge", json={}, headers=operator)
    assert r.status_code == 409


def test_comment_roundtrip_validation_and_no_state_change(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"])
    url = f"{BASE}/incidents/{inc.id}"
    r = client.post(f"{url}/comments", json={"text": "looking into it"}, headers=operator)
    assert r.status_code == 200 and r.json()["lifecycle_state"] == "detected"
    for bad in ({"text": ""}, {"text": "x" * 2001}, {}):
        assert client.post(f"{url}/comments", json=bad, headers=operator).status_code == 422
    events = client.get(f"{url}/timeline", headers=operator).json()["items"]
    assert [e["event_type"] for e in events] == ["detected", "comment"]
    assert events[1]["detail"]["text"] == "looking into it"
    assert events[1]["actor"].startswith("human:")


def test_resolve_manual_override_requires_reason(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"])
    url = f"{BASE}/incidents/{inc.id}/resolve"
    for body in (
        {"resolution_method": "manual_override"},
        {"resolution_method": "manual_override", "resolution_reason": "  "},
    ):
        r = client.post(url, json=body, headers=operator)
        assert r.status_code == 400 and r.json()["error"]["code"] == "RESOLUTION_REASON_REQUIRED"
    r = client.post(
        url,
        json={"resolution_method": "manual_override", "resolution_reason": "verified upstream"},
        headers=operator,
    )
    assert r.status_code == 200
    assert r.json()["lifecycle_state"] == "resolved" and r.json()["resolved_at"]
    tl = client.get(f"{BASE}/incidents/{inc.id}/timeline", headers=operator).json()["items"]
    resolved = [e for e in tl if e["event_type"] == "resolved"][0]
    assert resolved["detail"]["resolution_method"] == "manual_override"
    assert resolved["detail"]["automatic"] is False


def test_resolve_system_method_needs_cleared_condition(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"])
    url = f"{BASE}/incidents/{inc.id}/resolve"
    r = client.post(url, json={"resolution_method": "system_detected_recovery"}, headers=operator)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONDITION_NOT_CLEARED"
    cleared = mk_incident(db, pipes["market_pulse"], condition_cleared_at=NOW)
    r = client.post(
        f"{BASE}/incidents/{cleared.id}/resolve",
        json={"resolution_method": "system_detected_recovery"},
        headers=operator,
    )
    assert r.status_code == 200 and r.json()["status"] == "resolved"


def test_resolve_automated_revalidation_unavailable_and_bad_method(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"])
    url = f"{BASE}/incidents/{inc.id}/resolve"
    r = client.post(url, json={"resolution_method": "automated_revalidation"}, headers=operator)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "RESOLUTION_METHOD_UNAVAILABLE"
    assert client.post(url, json={"resolution_method": "nope"}, headers=operator).status_code == 422
    assert client.post(url, json={}, headers=operator).status_code == 422


def test_close_reopen_cycle_and_state_conflicts(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"], type="run_failed")
    url = f"{BASE}/incidents/{inc.id}"
    r = client.post(f"{url}/reopen", json={}, headers=operator)  # not terminal
    assert r.status_code == 409 and r.json()["error"]["code"] == "INCIDENT_STATE_CONFLICT"
    r = client.post(f"{url}/close-no-action", json={"reason": "noise"}, headers=operator)
    assert r.status_code == 200 and r.json()["lifecycle_state"] == "closed_no_action"
    # terminal incidents reject resolve/close/acknowledge
    for action, body in (
        ("close-no-action", {}),
        ("acknowledge", {}),
        ("resolve", {"resolution_method": "manual_override", "resolution_reason": "x"}),
    ):
        r = client.post(f"{url}/{action}", json=body, headers=operator)
        assert r.status_code == 409, action
        assert r.json()["error"]["code"] == "INCIDENT_STATE_CONFLICT"
    r = client.post(f"{url}/reopen", json={"reason": "came back"}, headers=operator)
    assert r.status_code == 200
    body = r.json()
    assert body["lifecycle_state"] == "reopened" and body["resolved_at"] is None
    assert body["acknowledged_at"] is None and body["condition_cleared_at"] is None
    events = [
        e["event_type"] for e in client.get(f"{url}/timeline", headers=operator).json()["items"]
    ]
    assert events == ["detected", "closed_no_action", "reopened"]


def test_close_and_reopen_without_body(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"])
    url = f"{BASE}/incidents/{inc.id}"
    assert client.post(f"{url}/close-no-action", headers=operator).status_code == 200
    assert client.post(f"{url}/reopen", headers=operator).status_code == 200


def test_timeline_is_chronological_and_paginates(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"])
    url = f"{BASE}/incidents/{inc.id}"
    for n in range(3):
        client.post(f"{url}/comments", json={"text": f"c{n}"}, headers=operator)
    page = client.get(f"{url}/timeline", params={"limit": 2}, headers=operator).json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    rest = client.get(
        f"{url}/timeline", params={"limit": 2, "cursor": page["next_cursor"]}, headers=operator
    ).json()
    both = page["items"] + rest["items"]
    assert len(both) == 4 and rest["next_cursor"] is None
    stamps = [e["occurred_at"] for e in both]
    assert stamps == sorted(stamps)
    assert [e["detail"].get("text") for e in both[1:]] == ["c0", "c1", "c2"]


def test_failed_write_rolls_back_cleanly(client, pipes, db, operator):
    """A rejected transition leaves state and audit untouched (state+event are one transaction)."""
    term = mk_incident(
        db, pipes["market_pulse"], lifecycle_state="resolved", status="resolved", resolved_at=NOW
    )
    url = f"{BASE}/incidents/{term.id}"
    assert client.post(f"{url}/acknowledge", json={}, headers=operator).status_code == 409
    tl = client.get(f"{url}/timeline", headers=operator).json()["items"]
    assert [e["event_type"] for e in tl] == ["detected"]


def test_overview_open_incident_count_and_thresholds(client, pipes, db, viewer):
    mk_incident(db, pipes["market_pulse"])
    mk_incident(db, pipes["market_pulse"], type="run_stuck")
    mk_incident(
        db,
        pipes["market_pulse"],
        type="schema_drift",
        lifecycle_state="resolved",
        status="resolved",
        resolved_at=NOW,
    )
    items = client.get(f"{BASE}/metrics/overview", headers=viewer).json()["items"]
    counts = {i["slug"]: i["open_incident_count"] for i in items}
    assert counts == {"market_pulse": 2, "air_quality": 0}
    pipe = client.get(f"{BASE}/pipelines/market_pulse", headers=viewer).json()
    assert pipe["partial_streak_threshold"] >= 2
    assert pipe["connector_unavailable_threshold"] == 3


def test_freshness_debounce_uses_pipeline_threshold(client, pipes, db, viewer):
    p = pipes["market_pulse"]
    p.connector_unavailable_threshold = 2
    db.add(
        PipelineRun(
            pipeline_id=p.id,
            external_run_key="r1",
            started_at=NOW - timedelta(minutes=10),
            raw_status="success",
            normalized_status="succeeded",
            source_payload={},
            content_hash="h",
        )
    )
    db.add(
        SyncState(
            pipeline_id=p.id,
            connector_health="error",
            consecutive_poll_failures=2,
            last_successful_poll_at=NOW - timedelta(hours=1),
        )
    )
    db.commit()
    r = client.get(f"{BASE}/pipelines/market_pulse/freshness", headers=viewer)
    assert r.json()["observed_health"] == "unknown"
    p.connector_unavailable_threshold = 5
    db.commit()
    r = client.get(f"{BASE}/pipelines/market_pulse/freshness", headers=viewer)
    assert r.json()["observed_health"] != "unknown"


def test_timeline_keeps_write_order_when_occurred_at_ties(client, pipes, db, operator):
    inc = mk_incident(db, pipes["market_pulse"])
    for n in range(5):  # identical occurred_at; random uuids must not decide the order
        add_event(db, inc, actor="system", event_type="comment", now=NOW, detail={"n": n})
    db.commit()
    url = f"{BASE}/incidents/{inc.id}/timeline"
    got, cursor = [], None
    while True:
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        body = client.get(url, params=params, headers=operator).json()
        got += [e["detail"].get("n") for e in body["items"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert got == [None, 0, 1, 2, 3, 4]
    assert client.get(url, params={"cursor": "zzz"}, headers=operator).status_code == 422
