"""App-level behaviour that needs no database (create_app never connects)."""

import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from dataops_ai.api.app import create_app
from dataops_ai.api.config import Settings

SECRET = "t3st-only-Zk9qLw2VxR7mPb4Nc8Ye1HdGf6UsA0Tj"
ORIGIN = "http://localhost:3000"


@pytest.fixture
def client():
    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://u:p@127.0.0.1:1/none",
        jwt_secret=SECRET,
        cors_allowed_origins=ORIGIN,
    )
    app = create_app(settings)

    @app.get("/boom")
    def boom():
        raise RuntimeError("super-secret-internal-detail")

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.state.engine.dispose()


def _assert_envelope(resp, status, code):
    assert resp.status_code == status
    err = resp.json()["error"]
    assert err["code"] == code
    assert set(err) == {"code", "message", "details", "request_id"}
    assert err["request_id"] == resp.headers["X-Request-ID"]
    return err


def test_healthz_touches_nothing(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["X-Request-ID"]


def test_404_envelope(client):
    _assert_envelope(client.get("/nope"), 404, "NOT_FOUND")


def test_422_envelope_does_not_echo_input(client):
    r = client.post("/api/v1/auth/login", json={"email": "a@b.co", "password": 123456789012345})
    err = _assert_envelope(r, 422, "VALIDATION_ERROR")
    assert "123456789012345" not in r.text
    assert err["details"]["errors"]


def test_500_envelope_hides_internals(client):
    r = client.get("/boom")
    _assert_envelope(r, 500, "INTERNAL_ERROR")
    assert "super-secret" not in r.text and "Traceback" not in r.text


def test_401_missing_token_has_www_authenticate(client):
    r = client.get("/api/v1/auth/me")
    _assert_envelope(r, 401, "AUTH_TOKEN_MISSING")
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_401_garbage_token(client):
    r = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer abc.def.ghi"})
    _assert_envelope(r, 401, "AUTH_TOKEN_INVALID")
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_csrf_header_required_on_refresh_before_anything_else(client):
    client.cookies.set("refresh_token", "x", path="/api/v1/auth")
    r = client.post("/api/v1/auth/refresh")
    _assert_envelope(r, 403, "AUTH_CSRF_REQUIRED")
    r = client.post("/api/v1/auth/refresh", headers={"X-DataOps-CSRF": "0"})
    _assert_envelope(r, 403, "AUTH_CSRF_REQUIRED")


def test_request_id_echoed_when_valid_replaced_when_not(client):
    assert (
        client.get("/healthz", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"]
        == "abc-123"
    )
    bad = client.get("/healthz", headers={"X-Request-ID": "bad id\twith spaces"})
    assert bad.headers["X-Request-ID"] != "bad id\twith spaces"


def test_cors_allowed_origin_and_headers(client):
    r = client.options(
        "/api/v1/auth/refresh",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "X-DataOps-CSRF, Content-Type",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == ORIGIN
    assert r.headers["access-control-allow-credentials"] == "true"
    allowed = r.headers["access-control-allow-headers"].lower()
    assert "x-dataops-csrf" in allowed
    assert r.headers["X-Request-ID"]


def test_cors_disallowed_origin_gets_no_allow_origin(client):
    r = client.get("/healthz", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_500_still_carries_cors_headers(client):
    r = client.get("/boom", headers={"Origin": ORIGIN})
    assert r.headers["access-control-allow-origin"] == ORIGIN


def test_openapi_export_is_valid_and_recovery_steps_are_separate():
    out = subprocess.run(
        [sys.executable, "-m", "dataops_ai.openapi_export"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    spec = json.loads(out)
    paths = set(spec["paths"])
    assert {
        "/healthz",
        "/readyz",
        "/api/v1/auth/login",
        "/api/v1/auth/refresh",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
    } <= paths
    # approve, execute and validate stay separate human-gated steps (CLAUDE.md, ADR 0013)
    steps = {p.rsplit("/", 1)[-1] for p in paths if p.startswith("/api/v1/recovery-actions/{")}
    assert {"approve", "reject", "execute", "validate", "audit"} <= steps
    assert not any("public" in p or "demo" in p for p in paths)
