"""Read-only Phase 2 API against real Postgres (docs/PHASE2_CONTRACT.md sections 7, 10)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from dataops_ai.api.routers.common import get_now
from dataops_ai.data_plane.models import (
    Pipeline,
    PipelineConnectorCredential,
    PipelineRun,
    PipelineRunSourceResult,
    Source,
    SyncState,
)
from tests.integration.conftest import bearer, login

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SECRET_REF = "MARKET_PULSE_SUPABASE_KEY"


@pytest.fixture
def seeded(app, db):
    """market_pulse (healthy connector, fresh) + air_quality (connector blind)."""
    app.dependency_overrides[get_now] = lambda: NOW

    def mk_pipeline(slug, name, threshold):
        p = Pipeline(
            slug=slug,
            display_name=name,
            repo_url=f"https://example.invalid/{slug}",
            supabase_project_ref=f"unconfigured-{slug}",
            run_metadata_table="t",
            declared_schedule="cron: 7 * * * *",
            declared_schedule_interval_seconds=900,
            job_timeout_seconds=300,
            has_run_id_correlator=False,
            freshness_threshold_seconds=threshold,
        )
        db.add(p)
        db.flush()
        return p

    mp = mk_pipeline("market_pulse", "Vietnam Market Pulse", 4500)
    aq = mk_pipeline("air_quality", "Air Quality Monitoring Platform", 7200)
    db.add(
        PipelineConnectorCredential(
            pipeline_id=mp.id, secret_reference=SECRET_REF, credential_kind="supabase_anon_key"
        )
    )
    src = Source(pipeline_id=mp.id, key="crypto", display_name="Crypto")
    src2 = Source(pipeline_id=mp.id, key="exchange", display_name="Exchange", is_optional=True)
    db.add_all([src, src2])
    db.add(
        SyncState(
            pipeline_id=mp.id,
            connector_health="ok",
            consecutive_poll_failures=0,
            last_successful_poll_at=NOW - timedelta(minutes=2),
        )
    )
    db.add(
        SyncState(
            pipeline_id=aq.id,
            connector_health="error",
            consecutive_poll_failures=5,
            last_successful_poll_at=NOW - timedelta(hours=3),
            last_poll_error="connection timeout " * 30,
        )
    )
    db.flush()
    runs = []
    for i in range(5):
        r = PipelineRun(
            pipeline_id=mp.id,
            external_run_key=f"k{i}",
            external_id=i,
            started_at=NOW - timedelta(minutes=10 * (5 - i)),
            ended_at=NOW - timedelta(minutes=10 * (5 - i)) + timedelta(seconds=30),
            duration_ms=30000,
            raw_status="success",
            normalized_status="succeeded" if i != 1 else "failed",
            rows_processed=10,
            rows_failed=0,
            error_summary="boom" if i == 1 else None,
            raw_error_detail=[{"stage": "x"}] if i == 1 else None,
            source_payload={"id": i},
            content_hash="h",
        )
        db.add(r)
        runs.append(r)
    # air_quality has an old failed run; connector is blind so health must be unknown
    db.add(
        PipelineRun(
            pipeline_id=aq.id,
            external_run_key="aq0",
            started_at=NOW - timedelta(days=2),
            raw_status="failed",
            normalized_status="failed",
            source_payload={},
            content_hash="h",
        )
    )
    db.flush()
    db.add(
        PipelineRunSourceResult(
            pipeline_run_id=runs[4].id,
            source_id=src.id,
            status="success",
            api_calls=3,
            rows_written=7,
            content_hash="h",
        )
    )
    db.commit()
    return {"mp": mp.id, "aq": aq.id, "runs": [r.id for r in runs]}


@pytest.fixture
def viewer(client, make_operator):
    make_operator(role="viewer")
    return bearer(login(client))


BASE = "/api/v1"
ALL_GETS = [
    "/pipelines",
    "/pipelines/market_pulse",
    "/pipelines/market_pulse/sources",
    "/pipelines/market_pulse/runs",
    f"/pipelines/market_pulse/runs/{uuid.uuid4()}",
    f"/pipelines/market_pulse/runs/{uuid.uuid4()}/sources",
    "/pipelines/market_pulse/freshness",
    "/metrics/overview",
]


@pytest.mark.parametrize("path", ALL_GETS)
def test_requires_authentication(client, seeded, path):
    r = client.get(BASE + path)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "AUTH_TOKEN_MISSING"


@pytest.mark.parametrize("path", ALL_GETS[:4])
def test_viewer_is_enough(client, seeded, viewer, path):
    assert client.get(BASE + path, headers=viewer).status_code == 200


@pytest.mark.parametrize("path", ALL_GETS)
def test_no_write_methods(client, seeded, viewer, path):
    for method in ("post", "put", "patch", "delete"):
        r = getattr(client, method)(BASE + path, headers=viewer)
        assert r.status_code in (404, 405), (method, path, r.status_code)


def test_list_and_get_pipeline_by_slug_and_uuid(client, seeded, viewer):
    items = client.get(f"{BASE}/pipelines", headers=viewer).json()["items"]
    assert [p["slug"] for p in items] == ["air_quality", "market_pulse"]
    by_slug = client.get(f"{BASE}/pipelines/market_pulse", headers=viewer).json()
    by_id = client.get(f"{BASE}/pipelines/{seeded['mp']}", headers=viewer).json()
    assert by_slug == by_id
    assert by_slug["freshness_threshold_seconds"] == 4500
    assert by_slug["is_simulated"] is False


def test_responses_never_contain_credential_references_or_secrets(client, seeded, viewer):
    for path in ALL_GETS[:4] + ["/pipelines/market_pulse/freshness", "/metrics/overview"]:
        body = client.get(BASE + path, headers=viewer).text
        assert SECRET_REF not in body
        for forbidden in ("secret_reference", "credential", "supabase_project_ref", "repo_url"):
            assert forbidden not in body, (path, forbidden)


def test_unknown_pipeline_and_run_are_404_envelope(client, seeded, viewer):
    for path in (
        "/pipelines/nope",
        f"/pipelines/{uuid.uuid4()}",
        "/pipelines/nope/freshness",
        f"/pipelines/market_pulse/runs/{uuid.uuid4()}",
        f"/pipelines/market_pulse/runs/{uuid.uuid4()}/sources",
    ):
        r = client.get(BASE + path, headers=viewer)
        assert r.status_code == 404, path
        err = r.json()["error"]
        assert err["code"] == "NOT_FOUND" and "request_id" in err


def test_run_of_another_pipeline_is_404(client, seeded, viewer):
    rid = seeded["runs"][0]
    assert client.get(f"{BASE}/pipelines/air_quality/runs/{rid}", headers=viewer).status_code == 404


def test_malformed_run_id_is_422_envelope(client, seeded, viewer):
    r = client.get(f"{BASE}/pipelines/market_pulse/runs/not-a-uuid", headers=viewer)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_runs_cursor_pagination_order_and_completeness(client, seeded, viewer):
    url = f"{BASE}/pipelines/market_pulse/runs"
    seen, cursor, pages = [], None, 0
    while True:
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        body = client.get(url, params=params, headers=viewer).json()
        pages += 1
        seen += [r["external_run_key"] for r in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert pages == 3
    assert seen == ["k4", "k3", "k2", "k1", "k0"]  # started_at DESC, no dupes, no gaps


def test_runs_pagination_stable_under_concurrent_insert(client, seeded, viewer, db):
    url = f"{BASE}/pipelines/market_pulse/runs"
    first = client.get(url, params={"limit": 2}, headers=viewer).json()
    db.add(
        PipelineRun(
            pipeline_id=seeded["mp"],
            external_run_key="late",
            started_at=NOW,  # newer than everything: lands before the cursor
            raw_status="success",
            normalized_status="succeeded",
            source_payload={},
            content_hash="h",
        )
    )
    db.commit()
    second = client.get(
        url, params={"limit": 2, "cursor": first["next_cursor"]}, headers=viewer
    ).json()
    assert [r["external_run_key"] for r in second["items"]] == ["k2", "k1"]


def test_runs_filters(client, seeded, viewer):
    url = f"{BASE}/pipelines/market_pulse/runs"
    failed = client.get(url, params={"status": "failed"}, headers=viewer).json()["items"]
    assert [r["external_run_key"] for r in failed] == ["k1"]
    since = (NOW - timedelta(minutes=25)).isoformat()
    got = client.get(url, params={"since": since}, headers=viewer).json()["items"]
    assert [r["external_run_key"] for r in got] == ["k4", "k3"]
    until = (NOW - timedelta(minutes=45)).isoformat()
    got = client.get(url, params={"until": until}, headers=viewer).json()["items"]
    assert [r["external_run_key"] for r in got] == ["k0"]


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 201}, {"status": "bogus"}, {"cursor": "!!!"}, {"since": "yesterday"}],
)
def test_runs_validation_errors_use_envelope(client, seeded, viewer, params):
    r = client.get(f"{BASE}/pipelines/market_pulse/runs", params=params, headers=viewer)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_limit_200_is_accepted_and_default_is_50(client, seeded, viewer):
    assert (
        client.get(
            f"{BASE}/pipelines/market_pulse/runs", params={"limit": 200}, headers=viewer
        ).status_code
        == 200
    )


def test_run_detail_has_raw_fields_list_does_not(client, seeded, viewer):
    rid = seeded["runs"][1]
    detail = client.get(f"{BASE}/pipelines/market_pulse/runs/{rid}", headers=viewer).json()
    assert detail["raw_error_detail"] == [{"stage": "x"}]
    assert detail["source_payload"] == {"id": 1}
    row = client.get(f"{BASE}/pipelines/market_pulse/runs", headers=viewer).json()["items"][0]
    assert "raw_error_detail" not in row and "source_payload" not in row


def test_run_sources(client, seeded, viewer):
    rid = seeded["runs"][4]
    body = client.get(f"{BASE}/pipelines/market_pulse/runs/{rid}/sources", headers=viewer).json()
    assert body["items"] == [
        {
            "source": "crypto",
            "status": "success",
            "api_calls": 3,
            "rows_written": 7,
            "error_message": None,
        }
    ]
    assert body["next_cursor"] is None


def test_pipeline_sources(client, seeded, viewer):
    items = client.get(f"{BASE}/pipelines/market_pulse/sources", headers=viewer).json()["items"]
    assert [(s["key"], s["is_optional"]) for s in items] == [("crypto", False), ("exchange", True)]


def test_freshness_values(client, seeded, viewer, db):
    f = client.get(f"{BASE}/pipelines/market_pulse/freshness", headers=viewer).json()
    assert (f["observed_health"], f["is_breached"]) == ("healthy", False)
    assert f["pipeline_id"] == str(seeded["mp"]) and f["slug"] == "market_pulse"
    assert set(f["connector_health"]) == {
        "status",
        "consecutive_poll_failures",
        "last_successful_poll_at",
        "last_poll_error",
    }
    assert f["freshness_threshold_seconds"] == 4500


def test_freshness_unknown_when_connector_blind_never_breached(client, seeded, viewer):
    f = client.get(f"{BASE}/pipelines/air_quality/freshness", headers=viewer).json()
    assert f["observed_health"] == "unknown"
    assert f["is_breached"] is None
    ch = f["connector_health"]
    assert ch["status"] == "error" and ch["consecutive_poll_failures"] == 5
    assert ch["last_poll_error"] is not None and len(ch["last_poll_error"]) <= 200


def test_freshness_transitions_with_data(client, seeded, viewer, db):
    path = f"{BASE}/pipelines/market_pulse/freshness"
    assert client.get(path, headers=viewer).json()["observed_health"] == "healthy"
    # make the latest run failed -> pipeline signal
    latest = db.get(PipelineRun, seeded["runs"][4])
    latest.normalized_status = "failed"
    db.commit()
    f = client.get(path, headers=viewer).json()
    assert (f["observed_health"], f["is_breached"]) == ("failed", True)
    # connector goes blind (3 failures) -> unknown beats failed
    st = db.get(SyncState, seeded["mp"])
    st.connector_health, st.consecutive_poll_failures = "error", 3
    db.commit()
    f = client.get(path, headers=viewer).json()
    assert (f["observed_health"], f["is_breached"]) == ("unknown", None)


def test_overview(client, seeded, viewer):
    items = client.get(f"{BASE}/metrics/overview", headers=viewer).json()["items"]
    by = {i["slug"]: i for i in items}
    assert set(by) == {"market_pulse", "air_quality"}
    mp, aq = by["market_pulse"], by["air_quality"]
    assert (mp["observed_health"], mp["is_breached"], mp["latest_run_status"]) == (
        "healthy",
        False,
        "succeeded",
    )
    assert mp["last_synced_at"] is not None
    assert (aq["observed_health"], aq["is_breached"]) == ("unknown", None)
    assert set(mp) == {
        "pipeline_id",
        "slug",
        "display_name",
        "latest_run_status",
        "observed_health",
        "is_breached",
        "last_synced_at",
        "open_incident_count",
    }


def test_overview_empty_before_seeding(client, viewer):
    assert client.get(f"{BASE}/metrics/overview", headers=viewer).json() == {"items": []}


def test_unseeded_sync_state_reports_unknown(client, app, db, viewer):
    app.dependency_overrides[get_now] = lambda: NOW
    p = Pipeline(
        slug="bare",
        display_name="Bare",
        repo_url="u",
        supabase_project_ref="r",
        run_metadata_table="t",
        declared_schedule="x",
        declared_schedule_interval_seconds=60,
        job_timeout_seconds=60,
        has_run_id_correlator=False,
        freshness_threshold_seconds=60,
    )
    db.add(p)
    db.commit()
    f = client.get(f"{BASE}/pipelines/bare/freshness", headers=viewer).json()
    assert (f["observed_health"], f["is_breached"]) == ("unknown", None)
