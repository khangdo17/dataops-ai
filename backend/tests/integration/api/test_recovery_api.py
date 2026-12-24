"""Phase 5 API: authentication, roles, the recovery:execute scope and the full flow."""

from __future__ import annotations

import uuid

import pytest

from dataops_ai.data_plane.repository.detection import seed_detection_defaults
from tests.integration.conftest import bearer, login

BASE = "/api/v1"
ID = uuid.uuid4()
PROTECTED = [
    ("get", f"/incidents/{ID}/recovery-recommendations"),
    ("get", f"/incidents/{ID}/recovery-actions"),
    ("post", f"/incidents/{ID}/recovery-actions"),
    ("get", "/recovery-actions"),
    ("get", f"/recovery-actions/{ID}"),
    ("get", f"/recovery-actions/{ID}/audit"),
    ("post", f"/recovery-actions/{ID}/approve"),
    ("post", f"/recovery-actions/{ID}/reject"),
    ("post", f"/recovery-actions/{ID}/execute"),
    ("post", f"/recovery-actions/{ID}/validate"),
    ("get", "/simulation/scenarios"),
    ("get", "/simulation/runs"),
    ("post", "/simulation/runs"),
    ("delete", f"/simulation/runs/{ID}"),
]


@pytest.mark.parametrize("method,path", PROTECTED)
def test_anonymous_requests_are_rejected(client, method, path):
    assert getattr(client, method)(BASE + path).status_code == 401


@pytest.fixture
def who(client, make_operator, db):
    seed_detection_defaults(db)
    db.commit()

    def make(role, recovery=False):
        email = f"{role}{int(recovery)}@example.test"
        make_operator(email=email, role=role, recovery=recovery)
        return bearer(login(client, email=email))

    return make


def test_viewer_cannot_write(client, who):
    viewer = who("viewer")
    body = {"scenario_key": "pipeline_failure"}
    assert client.post(f"{BASE}/simulation/runs", json=body, headers=viewer).status_code == 403
    assert client.get(f"{BASE}/simulation/scenarios", headers=viewer).status_code == 200


def test_flow_over_http_and_execute_needs_the_scope(client, who):
    operator, admin = who("operator"), who("admin", recovery=True)
    body = {"scenario_key": "pipeline_failure", "pipeline_template": "market_pulse"}
    run = client.post(f"{BASE}/simulation/runs", json=body, headers=operator)
    assert run.status_code == 201, run.text
    incident = run.json()["resulting_incident_id"]
    assert client.get(f"{BASE}/incidents/{incident}", headers=operator).json()["is_simulated"]
    recs = client.get(f"{BASE}/incidents/{incident}/recovery-recommendations", headers=operator)
    assert [r["action_type"] for r in recs.json()["items"]][0] == "advisory_retry"
    assert all(r["deep_link"] is None for r in recs.json()["items"])

    action = client.post(
        f"{BASE}/incidents/{incident}/recovery-actions",
        json={"action_type": "advisory_retry"},
        headers=operator,
    )
    assert action.status_code == 201, action.text
    url = f"{BASE}/recovery-actions/{action.json()['id']}"
    assert action.json()["executor"] == "mock_action"
    assert client.post(f"{url}/execute", headers=admin).status_code == 409  # not approved yet
    assert client.post(f"{url}/approve", headers=operator).json()["status"] == "approved"
    assert client.post(f"{url}/execute", headers=operator).status_code == 403
    assert client.post(f"{url}/execute", headers=admin).json()["status"] == "executing"
    validated = client.post(f"{url}/validate", headers=operator).json()
    assert validated["validation_result"] in ("original_source_recovered", "pending")
    assert len(client.get(f"{url}/audit", headers=operator).json()) >= 3
    listed = client.get(f"{BASE}/recovery-actions", headers=operator).json()
    assert listed[0]["pipeline_slug"].startswith("sim_market_pulse_")
    assert client.get(f"{BASE}/pipelines", headers=operator).json()["items"] == []

    cleaned = client.delete(f"{BASE}/simulation/runs/{run.json()['id']}", headers=operator)
    assert cleaned.json()["status"] == "cleaned_up"
