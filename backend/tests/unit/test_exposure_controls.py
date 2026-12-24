"""Readiness gating, client address trust, rate limiting. No database is reachable here."""

import pytest
from fastapi.testclient import TestClient

from dataops_ai.api.app import create_app
from dataops_ai.api.auth import router
from dataops_ai.api.client_ip import client_key
from dataops_ai.api.config import Settings
from dataops_ai.api.ratelimit import MAX_TRACKED_CLIENTS, SlidingWindow

TOKEN = "readiness-" + "t0k3n" * 8
ORIGIN = "https://ui.test"


def app_with(**kw):
    return create_app(
        Settings(
            app_env="prod",
            database_url="postgresql+psycopg://u:p@127.0.0.1:1/nodb",
            jwt_secret="Zq8-" * 12 + "mW3xLp9",
            cookie_secure=True,
            cors_allowed_origins=ORIGIN,
            **kw,
        )
    )


def test_prod_readyz_needs_the_token_and_never_touches_the_database_without_it(monkeypatch):
    app = app_with(readiness_token=TOKEN)
    connects = []
    real = app.state.engine.connect
    monkeypatch.setattr(app.state.engine, "connect", lambda: connects.append(1) or real())
    c = TestClient(app)
    assert c.get("/readyz").status_code == 403
    assert c.get("/readyz", headers={"X-Readiness-Token": "nope"}).status_code == 403
    assert c.get("/healthz").status_code == 200
    assert connects == []
    assert c.get("/readyz", headers={"X-Readiness-Token": TOKEN}).status_code == 503
    assert connects == [1]


def test_prod_readyz_is_disabled_when_no_token_is_configured():
    c = TestClient(app_with())
    assert c.get("/readyz", headers={"X-Readiness-Token": ""}).status_code == 403


def scope(peer="10.0.0.1", headers=()):
    return {"client": (peer, 1), "headers": [(k.encode(), v.encode()) for k, v in headers]}


def test_forwarded_headers_are_ignored_unless_named():
    forged = [("x-forwarded-for", "1.2.3.4"), ("cf-connecting-ip", "1.2.3.4")]
    assert client_key(scope(headers=forged), "") == "10.0.0.1"
    assert client_key(scope(headers=forged[:1]), "cf-connecting-ip") == "10.0.0.1"
    assert client_key(scope(headers=forged), "cf-connecting-ip") == "1.2.3.4"


@pytest.mark.parametrize("values", [["junk"], ["1.1.1.1, 2.2.2.2"], ["1.1.1.1", "2.2.2.2"]])
def test_malformed_or_repeated_header_falls_back_to_the_peer(values):
    headers = [("cf-connecting-ip", v) for v in values]
    assert client_key(scope(headers=headers), "cf-connecting-ip") == "10.0.0.1"


def test_ipv6_is_grouped_by_64():
    a = client_key(scope("2001:db8:1:2::1"), "")
    assert (
        a
        == client_key(scope("2001:db8:1:2:ffff::9"), "")
        != client_key(scope("2001:db8:1:3::1"), "")
    )


def test_rate_limit_is_per_client_exempts_healthz_and_keeps_cors():
    c = TestClient(
        app_with(
            client_ip_header="cf-connecting-ip", rate_limit_per_minute=3, readiness_token=TOKEN
        )
    )
    a = {"CF-Connecting-IP": "203.0.113.1", "Origin": ORIGIN}
    assert [c.get("/readyz", headers=a).status_code for _ in range(3)] == [403] * 3
    limited = c.get("/readyz", headers=a)
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
    assert limited.headers["access-control-allow-origin"] == ORIGIN
    assert c.get("/healthz", headers=a).status_code == 200
    assert c.get("/readyz", headers={"CF-Connecting-IP": "203.0.113.2"}).status_code == 403


def test_auth_paths_have_a_tighter_limit():
    c = TestClient(app_with(auth_rate_limit_per_minute=2))
    codes = [c.post("/api/v1/auth/refresh").status_code for _ in range(3)]
    assert codes == [403, 403, 429]  # 403 = missing CSRF header, before any database access


def test_oversized_and_unsized_bodies_are_refused():
    c = TestClient(app_with())
    assert c.post("/api/v1/auth/login", content=b"x" * 70_000).status_code == 413
    assert c.post("/api/v1/auth/login", content=iter([b"x"])).status_code == 411


def test_prod_defaults_are_on_and_tracking_is_bounded():
    s = app_with().state.settings
    assert (s.rate_limit_per_minute, s.auth_rate_limit_per_minute) == (240, 20)
    w = SlidingWindow(1)
    for i in range(MAX_TRACKED_CLIENTS + 10):
        w.hit(str(i))
    assert len(w._hits) == MAX_TRACKED_CLIENTS


def test_busy_login_is_refused_before_database_or_password_work(monkeypatch):
    monkeypatch.setattr(router, "_SLOT_WAIT_SECONDS", 0)
    touched = []
    monkeypatch.setattr(router.auth_repo, "get_operator_by_email", lambda *a: touched.append("db"))
    monkeypatch.setattr(router, "dummy_hash", lambda: touched.append("hash"))
    c = TestClient(app_with())
    slots = [router._LOGIN_SLOTS.acquire(blocking=False) for _ in range(2)]
    try:
        r = c.post("/api/v1/auth/login", json={"email": "a@b.test", "password": "x"})
    finally:
        for _ in slots:
            router._LOGIN_SLOTS.release()
    assert r.status_code == 429 and r.headers["retry-after"] == "0"
    assert touched == []
