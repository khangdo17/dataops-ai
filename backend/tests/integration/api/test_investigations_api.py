"""Phase 4 investigation API against real Postgres (docs/PHASE4_CONTRACT.md sections 9 and 12).

The service entry points that the AI Engineer implements later (create/status) are replaced by
fakes here; reads use real rows. No provider call, no network.
"""

# ruff: noqa: F811
from __future__ import annotations

import sys
import types
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from dataops_ai.api.app import create_app
from dataops_ai.api.routers.common import get_now
from dataops_ai.bootstrap import create_operator
from dataops_ai.data_plane.models import Incident, Investigation, Pipeline
from dataops_ai.data_plane.repository.incidents import add_event
from dataops_ai.intelligence_plane.investigation import service
from tests.integration.api.test_incidents_api import NOW, auth, mk_incident, pipes  # noqa: F401
from tests.integration.conftest import STRONG_PASSWORD, bearer, login, make_settings

BASE = "/api/v1"


@pytest.fixture(autouse=True)
def fixed_clock(app):
    app.dependency_overrides[get_now] = lambda: NOW


@pytest.fixture
def viewer(client, make_operator):
    return auth(client, make_operator, "viewer")


@pytest.fixture
def operator(client, make_operator):
    return auth(client, make_operator, "operator")


def mk_inv(db, incident, *, minutes_ago=0, status="completed", **over):
    outcome = over.pop("outcome", "insufficient_evidence" if status == "completed" else None)
    inv = Investigation(
        incident_id=incident.id,
        pipeline_id=incident.pipeline_id,
        is_simulated=incident.is_simulated,
        status=status,
        outcome=outcome,
        provider=over.pop("provider", "offline"),
        model="offline-rules",
        prompt_version="p1",
        schema_version="s1",
        corpus_version="c1",
        evidence_snapshot_hash="h" + uuid.uuid4().hex,
        cache_key="k" + uuid.uuid4().hex,
        result=over.pop("result", {"incident_summary": "<b>x</b>", "root_cause_hypotheses": []}),
        evidence=[{"id": "E1", "type": "incident", "text": "stuck"}],
        created_at=NOW - timedelta(minutes=minutes_ago),
        **over,
    )
    db.add(inv)
    db.commit()
    return inv


def fake_status(enabled=True, **over):
    d = {
        "enabled": enabled,
        "provider": "offline",
        "live_enabled": False,
        "live_ready": False,
        "reasons": ["LIVE_DISABLED"],
        "models": {"investigation": "gpt-6-luna", "alt": "gpt-6.2-sol", "embedding": "e"},
        "prices_as_of": None,
        "budgets": {"daily": 0.0, "monthly": 0.0, "eval": 0.0},
        "spent": {"day": 0.0, "month": 0.0},
        "remaining": {"day": 0.0, "month": 0.0},
        "uncertain_usd": 0.0,
        "workers": 2,
    }
    d.update(over)
    return types.SimpleNamespace(as_dict=lambda: d)


# ---- auth matrix ---------------------------------------------------------------------------


def test_all_four_endpoints_require_authentication(client):
    i = uuid.uuid4()
    assert client.get(f"{BASE}/intelligence/status").status_code == 401
    assert client.post(f"{BASE}/incidents/{i}/investigations", json={}).status_code == 401
    assert client.get(f"{BASE}/incidents/{i}/investigations").status_code == 401
    assert client.get(f"{BASE}/investigations/{i}").status_code == 401


def test_viewer_cannot_post(client, pipes, db, viewer):  # noqa: F811
    inc = mk_incident(db, pipes["market_pulse"])
    r = client.post(f"{BASE}/incidents/{inc.id}/investigations", json={}, headers=viewer)
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN"


# ---- status --------------------------------------------------------------------------------


def test_status_passthrough_and_no_secrets(client, viewer, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-planted-fake-key-123456")
    monkeypatch.setattr(service, "intelligence_status", lambda s, settings, now: fake_status())
    r = client.get(f"{BASE}/intelligence/status", headers=viewer)
    assert r.status_code == 200
    body = r.json()
    assert body["live_ready"] is False and body["reasons"] == ["LIVE_DISABLED"]
    assert body["provider"] == "offline" and body["workers"] == 2
    assert "sk-planted" not in r.text and "api_key" not in r.text.lower()


def test_status_fail_closed_reasons_surface(client, viewer, monkeypatch):
    reasons = ["NO_API_KEY", "NO_PRICE"]
    monkeypatch.setattr(
        service,
        "intelligence_status",
        lambda s, settings, now: fake_status(
            provider="openai", live_enabled=True, live_ready=False, reasons=reasons
        ),
    )
    body = client.get(f"{BASE}/intelligence/status", headers=viewer).json()
    assert body["live_ready"] is False and body["reasons"] == reasons


# ---- POST ----------------------------------------------------------------------------------


def _patch_create(monkeypatch, fn):
    monkeypatch.setattr(service, "create_investigation", fn)


def test_post_created_is_202_and_commits(client, pipes, db, operator, monkeypatch):  # noqa: F811
    inc = mk_incident(db, pipes["market_pulse"])
    seen = {}

    def fake(session, incident_id, operator_id, now, model=None, *, settings):
        seen.update(model=model, incident_id=incident_id, operator_id=operator_id)
        inv = Investigation(
            incident_id=incident_id,
            pipeline_id=inc.pipeline_id,
            provider="offline",
            model="offline-rules",
            prompt_version="p",
            schema_version="s",
            corpus_version="c",
            evidence_snapshot_hash="h1",
            cache_key="k1",
        )
        session.add(inv)
        session.flush()
        return service.CreateResult(inv, True, False)

    _patch_create(monkeypatch, fake)
    r = client.post(
        f"{BASE}/incidents/{inc.id}/investigations", json={"model": "alt"}, headers=operator
    )
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["created"] is True and body["cached"] is False
    assert body["investigation"]["status"] == "pending"
    assert body["investigation"]["confidence_note"] == "heuristic, not a probability"
    assert seen["model"] == "alt"
    # committed: visible from another session
    assert db.get(Investigation, uuid.UUID(body["investigation"]["id"])) is not None


@pytest.mark.parametrize("created,cached", [(False, False), (False, True)])
def test_post_existing_or_cached_is_200(
    client,
    pipes,
    db,
    operator,
    monkeypatch,
    created,
    cached,  # noqa: F811
):
    inc = mk_incident(db, pipes["market_pulse"])
    inv = mk_inv(db, inc)
    _patch_create(
        monkeypatch,
        lambda *a, **k: service.CreateResult(db.get(Investigation, inv.id), created, cached),
    )
    r = client.post(f"{BASE}/incidents/{inc.id}/investigations", json={}, headers=operator)
    assert r.status_code == 200
    assert r.json()["created"] is created and r.json()["cached"] is cached
    assert r.json()["investigation"]["id"] == str(inv.id)


def test_post_empty_body_ok_and_idempotent_pair(client, pipes, db, operator, monkeypatch):  # noqa: F811
    inc = mk_incident(db, pipes["market_pulse"])
    inv = mk_inv(db, inc, status="running", outcome=None, result=None)
    _patch_create(
        monkeypatch,
        lambda *a, **k: service.CreateResult(db.get(Investigation, inv.id), False, False),
    )
    ids = {
        client.post(f"{BASE}/incidents/{inc.id}/investigations", headers=operator).json()[
            "investigation"
        ]["id"]
        for _ in range(2)
    }
    assert ids == {str(inv.id)}


@pytest.mark.parametrize(
    "exc,status,code",
    [
        (service.IntelligenceDisabled(), 503, "INTELLIGENCE_DISABLED"),
        (service.IncidentNotFound(), 404, "INCIDENT_NOT_FOUND"),
        (service.InvestigationNotAllowed(["NO_PRICE"]), 409, "INVESTIGATION_NOT_ALLOWED"),
    ],
)
def test_post_domain_errors(client, operator, monkeypatch, exc, status, code):
    def boom(*a, **k):
        raise exc

    _patch_create(monkeypatch, boom)
    r = client.post(f"{BASE}/incidents/{uuid.uuid4()}/investigations", json={}, headers=operator)
    assert r.status_code == status and r.json()["error"]["code"] == code
    if status == 409:
        assert r.json()["error"]["details"]["reasons"] == ["NO_PRICE"]


@pytest.mark.parametrize("body", [{"model": "gpt-9"}, {"model": "alt", "extra": 1}, {"model": 3}])
def test_post_malformed_is_422(client, operator, body):
    r = client.post(f"{BASE}/incidents/{uuid.uuid4()}/investigations", json=body, headers=operator)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_post_never_changes_incident_state(client, pipes, db, operator, monkeypatch):  # noqa: F811
    inc = mk_incident(db, pipes["market_pulse"])
    inv = mk_inv(db, inc)
    _patch_create(
        monkeypatch,
        lambda *a, **k: service.CreateResult(db.get(Investigation, inv.id), False, True),
    )
    client.post(f"{BASE}/incidents/{inc.id}/investigations", json={}, headers=operator)
    db.expire_all()
    fresh = db.get(Incident, inc.id)
    assert (fresh.lifecycle_state, fresh.status) == ("detected", "open")


# ---- reads ---------------------------------------------------------------------------------


def test_get_and_list_newest_first_with_keyset(client, pipes, db, viewer):  # noqa: F811
    inc = mk_incident(db, pipes["market_pulse"])
    ids = [
        mk_inv(
            db,
            inc,
            minutes_ago=m,
            status="failed",
            outcome=None,
            result=None,
            error_code="BUDGET_EXHAUSTED",
            error_detail="d",
        ).id
        for m in (30, 20, 10)
    ]
    r = client.get(f"{BASE}/incidents/{inc.id}/investigations?limit=2", headers=viewer)
    assert r.status_code == 200
    page = r.json()
    assert [i["id"] for i in page["items"]] == [str(ids[2]), str(ids[1])]
    assert page["next_cursor"]
    r2 = client.get(
        f"{BASE}/incidents/{inc.id}/investigations?limit=2&cursor={page['next_cursor']}",
        headers=viewer,
    )
    assert [i["id"] for i in r2.json()["items"]] == [str(ids[0])]
    assert r2.json()["next_cursor"] is None
    one = client.get(f"{BASE}/investigations/{ids[0]}", headers=viewer).json()
    assert (
        one["error_code"] == "BUDGET_EXHAUSTED"
        and one["usage"]["cost_basis"] == "computed_from_config"
    )
    assert one["usage"]["cost_usd"] == 0.0


def test_read_404s_and_bad_cursor(client, pipes, db, viewer):  # noqa: F811
    inc = mk_incident(db, pipes["market_pulse"])
    r = client.get(f"{BASE}/incidents/{uuid.uuid4()}/investigations", headers=viewer)
    assert r.status_code == 404 and r.json()["error"]["code"] == "INCIDENT_NOT_FOUND"
    r = client.get(f"{BASE}/investigations/{uuid.uuid4()}", headers=viewer)
    assert r.status_code == 404 and r.json()["error"]["code"] == "INVESTIGATION_NOT_FOUND"
    r = client.get(f"{BASE}/incidents/{inc.id}/investigations?cursor=zzz", headers=viewer)
    assert r.status_code == 422


def test_no_dedup_key_or_cache_key_leak_and_text_is_plain(client, pipes, db, viewer):  # noqa: F811
    inc = mk_incident(db, pipes["market_pulse"])
    inv = mk_inv(db, inc)
    r = client.get(f"{BASE}/investigations/{inv.id}", headers=viewer)
    assert inc.dedup_key not in r.text
    assert inv.cache_key not in r.text and inv.evidence_snapshot_hash not in r.text
    assert r.headers["content-type"].startswith("application/json")
    assert r.json()["result"]["incident_summary"] == "<b>x</b>"  # verbatim string, not interpreted


# ---- runtime wiring ------------------------------------------------------------------------


def _fake_runtime_module(monkeypatch):
    calls: list[str] = []

    class FakeRuntime:
        def __init__(self, session_factory, settings, **kw):
            calls.append("init")

        def reconcile(self, now=None):
            calls.append("reconcile")
            return 0

        def start(self):
            calls.append("start")

        def stop(self):
            calls.append("stop")

        def notify(self):
            calls.append("notify")

    mod = types.ModuleType("dataops_ai.intelligence_plane.investigation.runtime")
    mod.IntelligenceRuntime = FakeRuntime
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    return calls


def test_runtime_not_started_when_disabled(clean_db, monkeypatch):
    calls = _fake_runtime_module(monkeypatch)
    app = create_app(make_settings(clean_db, intelligence_enabled=False))
    with TestClient(app):
        assert app.state.intel_runtime is None
    app.state.engine.dispose()
    assert calls == []


def test_runtime_started_reconciled_and_stopped_when_enabled(clean_db, monkeypatch):
    calls = _fake_runtime_module(monkeypatch)
    app = create_app(make_settings(clean_db, intelligence_enabled=True))
    with TestClient(app):
        assert calls == ["init", "reconcile", "start"]
    app.state.engine.dispose()
    assert calls[-1] == "stop"


def test_post_reconciles_before_create_and_notifies_after_commit(clean_db, monkeypatch):
    calls = _fake_runtime_module(monkeypatch)
    app = create_app(make_settings(clean_db, intelligence_enabled=True))
    with app.state.session_factory() as s:
        create_operator(s, email="o@example.test", password=STRONG_PASSWORD, role="operator")
        s.commit()
    with TestClient(app) as c:
        h = bearer(login(c, email="o@example.test"))
        calls.clear()

        def missing(session, incident_id, operator_id, now, model=None, *, settings):
            calls.append("create")
            raise service.IncidentNotFound()

        monkeypatch.setattr(service, "create_investigation", missing)
        assert (
            c.post(f"{BASE}/incidents/{uuid.uuid4()}/investigations", headers=h).status_code == 404
        )
        assert calls == ["reconcile", "create"]  # nothing created -> no notify

        def created(session, incident_id, operator_id, now, model=None, *, settings):
            calls.append("create")
            pipe = Pipeline(
                slug="p1",
                display_name="p1",
                repo_url="https://example.invalid/p1",
                supabase_project_ref="unconfigured-p1",
                run_metadata_table="t",
                declared_schedule="cron: 7 * * * *",
                declared_schedule_interval_seconds=900,
                job_timeout_seconds=300,
                has_run_id_correlator=False,
                freshness_threshold_seconds=4500,
            )
            session.add(pipe)
            session.flush()
            inc = Incident(
                pipeline_id=pipe.id,
                type="run_failed",
                dedup_key="d",
                severity="info",
                status="open",
                lifecycle_state="detected",
                detected_at=NOW,
                summary="s",
                evidence={},
            )
            session.add(inc)
            session.flush()
            add_event(
                session,
                inc,
                actor="system",
                event_type="detected",
                now=NOW,
                to_state="detected",
            )
            inv = Investigation(
                incident_id=inc.id,
                pipeline_id=pipe.id,
                provider="offline",
                model="m",
                prompt_version="p",
                schema_version="s",
                corpus_version="c",
                evidence_snapshot_hash="h",
                cache_key="k",
            )
            session.add(inv)
            session.flush()
            return service.CreateResult(inv, True, False)

        monkeypatch.setattr(service, "create_investigation", created)
        calls.clear()
        r = c.post(f"{BASE}/incidents/{uuid.uuid4()}/investigations", headers=h)
        assert r.status_code == 202
        assert calls == ["reconcile", "create", "notify"]
    app.state.engine.dispose()


def test_real_status_disabled_by_default_and_fail_closed(client, viewer):
    body = client.get(f"{BASE}/intelligence/status", headers=viewer).json()
    assert body["enabled"] is False and body["live_ready"] is False
    assert "INTELLIGENCE_DISABLED" in body["reasons"]
    assert body["budgets"]["daily"] == 0 and body["remaining"]["day"] == 0
    assert "key" not in " ".join(body).lower()


def test_real_status_live_provider_without_key_is_not_ready(clean_db, make_operator, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = create_app(make_settings(clean_db, intelligence_enabled=True, llm_provider="openai"))
    with app.state.session_factory() as s:
        create_operator(s, email="v@example.test", password=STRONG_PASSWORD, role="viewer")
        s.commit()
    with TestClient(app) as c:
        h = bearer(login(c, email="v@example.test"))
        body = c.get(f"{BASE}/intelligence/status", headers=h).json()
    app.state.engine.dispose()
    assert body["enabled"] is True and body["live_ready"] is False
    assert {"LIVE_DISABLED", "NO_PRICE", "BUDGET_EXHAUSTED"} <= set(body["reasons"])


def test_real_post_disabled_is_503_and_enabled_offline_creates_then_reuses(
    clean_db, pipes, monkeypatch
):
    # Plane disabled (default): 503, nothing written.
    app = create_app(make_settings(clean_db))
    with app.state.session_factory() as s:
        create_operator(s, email="o@example.test", password=STRONG_PASSWORD, role="operator")
        s.commit()
    with TestClient(app) as c:
        h = bearer(login(c, email="o@example.test"))
        r = c.post(f"{BASE}/incidents/{uuid.uuid4()}/investigations", headers=h)
        assert r.status_code == 503 and r.json()["error"]["code"] == "INTELLIGENCE_DISABLED"
    app.state.engine.dispose()

    # Enabled + offline provider: first POST creates (202), second returns the active row (200).
    app = create_app(make_settings(clean_db, intelligence_enabled=True))
    with app.state.session_factory() as s:
        inc = mk_incident(s, pipes["market_pulse"])
        inc_id = inc.id
    with TestClient(app) as c:
        h = bearer(login(c, email="o@example.test"))
        r1 = c.post(f"{BASE}/incidents/{inc_id}/investigations", headers=h)
        assert r1.status_code in (200, 202), r1.text
        r2 = c.post(f"{BASE}/incidents/{inc_id}/investigations", headers=h)
        assert r2.status_code == 200 and r2.json()["created"] is False
        assert r2.json()["investigation"]["id"] == r1.json()["investigation"]["id"]
    app.state.engine.dispose()
