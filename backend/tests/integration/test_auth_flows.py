import jwt
from sqlalchemy import select, text

from dataops_ai.data_plane.models import OperatorAccount, RefreshToken
from tests.conftest import STRONG_PASSWORD, TEST_JWT_SECRET
from tests.integration.conftest import CSRF, bearer, login, make_settings


def test_login_success_body_and_cookie_flags(client, make_operator):
    make_operator(role="admin", recovery=True)
    r = login(client)
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 900 and body["access_token"]
    set_cookie = r.headers["set-cookie"]
    low = set_cookie.lower()
    assert set_cookie.startswith("refresh_token=")
    assert "httponly" in low and "samesite=strict" in low
    assert "path=/api/v1/auth" in low and "max-age=604800" in low
    assert "secure" not in low.replace("samesite", "")  # COOKIE_SECURE=false
    claims = jwt.decode(body["access_token"], TEST_JWT_SECRET, algorithms=["HS256"])
    assert claims["role"] == "admin" and claims["scope"] == ["recovery:execute"]
    assert STRONG_PASSWORD not in r.text


def test_cookie_secure_flag_when_enabled(clean_db, make_operator):
    from fastapi.testclient import TestClient

    from dataops_ai.api.app import create_app

    app = create_app(make_settings(clean_db, cookie_secure=True))
    try:
        from dataops_ai.bootstrap import create_operator

        with app.state.session_factory() as s:
            create_operator(s, email="op@example.test", password=STRONG_PASSWORD, role="viewer")
        with TestClient(app, base_url="https://testserver") as c:
            r = login(c)
            assert r.status_code == 200
            assert "; secure" in r.headers["set-cookie"].lower()
    finally:
        app.state.engine.dispose()


def test_login_email_is_case_insensitive(client, make_operator):
    make_operator(email="op@example.test")
    assert login(client, email="  OP@Example.TEST ").status_code == 200


def test_me(client, make_operator):
    op_id = make_operator(role="operator")
    r = client.get("/api/v1/auth/me", headers=bearer(login(client)))
    assert r.status_code == 200
    assert r.json() == {
        "id": str(op_id),
        "email": "op@example.test",
        "role": "operator",
        "recovery_execute_scope": False,
    }


def test_bad_credentials_are_indistinguishable(client, make_operator):
    make_operator()
    make_operator(email="off@example.test", active=False)
    cases = [
        login(client, password="wrong-password-xx"),
        login(client, email="nobody@example.test"),
        login(client, email="off@example.test"),  # correct password, inactive account
    ]
    for r in cases:
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
    assert len({r.json()["error"]["message"] for r in cases}) == 1
    assert all("refresh_token" not in r.headers.get("set-cookie", "") for r in cases)


def test_refresh_rotates_and_stores_only_hash(client, make_operator, db):
    make_operator()
    first = login(client)
    raw1 = client.cookies.get("refresh_token", path="/api/v1/auth")
    r = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.status_code == 200 and r.json()["access_token"]
    raw2 = client.cookies.get("refresh_token", path="/api/v1/auth")
    assert raw1 and raw2 and raw1 != raw2
    rows = db.scalars(select(RefreshToken).order_by(RefreshToken.issued_at)).all()
    assert len(rows) == 2
    old, new = rows
    assert old.revoked_at is not None and new.revoked_at is None
    assert new.rotated_from_id == old.id
    stored = {old.token_hash, new.token_hash}
    assert raw1 not in stored and raw2 not in stored
    assert all(len(h) == 64 for h in stored)
    # the new access token works
    assert client.get("/api/v1/auth/me", headers=bearer(r)).status_code == 200
    assert first.status_code == 200


def _age_rotations(db, seconds=60):
    """Age issued tokens by `seconds` so replays fall outside the reuse grace window."""
    db.execute(
        text("update refresh_token set issued_at = issued_at - make_interval(secs => :s)"),
        {"s": seconds},
    )
    db.commit()


def test_replay_within_grace_window_is_plain_failure_not_family_revocation(
    client, make_operator, db
):
    make_operator()
    login(client)
    old = client.cookies.get("refresh_token", path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 200
    newest = client.cookies.get("refresh_token", path="/api/v1/auth")
    client.cookies.clear()
    client.cookies.set("refresh_token", old, path="/api/v1/auth")
    r = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_INVALID"
    assert "set-cookie" not in r.headers  # nothing issued during the grace window
    # the legitimate newest token still works
    client.cookies.clear()
    client.cookies.set("refresh_token", newest, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 200


def test_reuse_detection_revokes_everything(client, make_operator, db):
    make_operator()
    login(client)
    old = client.cookies.get("refresh_token", path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 200
    newest = client.cookies.get("refresh_token", path="/api/v1/auth")
    _age_rotations(db)
    # attacker replays the rotated-away token
    client.cookies.clear()
    client.cookies.set("refresh_token", old, path="/api/v1/auth")
    r = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_REUSED"
    assert (
        db.scalar(
            select(text("count(*)"))
            .select_from(RefreshToken)
            .where(RefreshToken.revoked_at.is_(None))
        )
        == 0
    )
    # the legitimate newest token is now dead too
    client.cookies.clear()
    client.cookies.set("refresh_token", newest, path="/api/v1/auth")
    r = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_INVALID"


def test_reuse_only_affects_that_account(client, make_operator, db):
    make_operator()
    make_operator(email="other@example.test")
    login(client, email="other@example.test")
    other_raw = client.cookies.get("refresh_token", path="/api/v1/auth")
    client.cookies.clear()
    login(client)
    old = client.cookies.get("refresh_token", path="/api/v1/auth")
    client.post("/api/v1/auth/refresh", headers=CSRF)
    client.cookies.clear()
    client.cookies.set("refresh_token", old, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 401
    client.cookies.clear()
    client.cookies.set("refresh_token", other_raw, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 200


def test_refresh_missing_unknown_and_expired(client, make_operator, db):
    make_operator()
    r = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_INVALID"
    client.cookies.set("refresh_token", "unknown-token-value", path="/api/v1/auth")
    r = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.json()["error"]["code"] == "AUTH_REFRESH_INVALID"
    client.cookies.clear()
    login(client)
    db.execute(text("UPDATE refresh_token SET expires_at = now() - interval '1 minute'"))
    db.commit()
    r = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_INVALID"


def test_csrf_header_required_on_refresh_and_logout(client, make_operator):
    make_operator()
    r = login(client)
    for headers in ({}, {"X-DataOps-CSRF": "0"}):
        resp = client.post("/api/v1/auth/refresh", headers=headers)
        assert resp.status_code == 403 and resp.json()["error"]["code"] == "AUTH_CSRF_REQUIRED"
        resp = client.post("/api/v1/auth/logout", headers={**bearer(r), **headers})
        assert resp.status_code == 403 and resp.json()["error"]["code"] == "AUTH_CSRF_REQUIRED"


def test_refresh_does_not_consume_token_when_csrf_missing(client, make_operator):
    make_operator()
    login(client)
    client.post("/api/v1/auth/refresh")  # 403
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 200


def test_logout_revokes_token_and_clears_cookie(client, make_operator, db):
    make_operator()
    r = login(client)
    raw = client.cookies.get("refresh_token", path="/api/v1/auth")
    out = client.post("/api/v1/auth/logout", headers={**bearer(r), **CSRF})
    assert out.status_code == 204 and out.content == b""
    sc = out.headers["set-cookie"].lower()
    assert "refresh_token=" in sc and ("max-age=0" in sc or "expires=" in sc)
    assert "path=/api/v1/auth" in sc
    assert db.scalar(select(RefreshToken.revoked_at)) is not None
    client.cookies.set("refresh_token", raw, path="/api/v1/auth")
    again = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert again.status_code == 401
    # logout is not theft evidence: plain failure, no family revocation
    assert again.json()["error"]["code"] == "AUTH_REFRESH_INVALID"


def test_replay_after_logout_does_not_revoke_other_sessions(client, make_operator, db):
    make_operator()
    r1 = login(client)
    raw1 = client.cookies.get("refresh_token", path="/api/v1/auth")
    client.post("/api/v1/auth/logout", headers={**bearer(r1), **CSRF})
    login(client)  # second session
    other = client.cookies.get("refresh_token", path="/api/v1/auth")
    client.cookies.clear()
    client.cookies.set("refresh_token", raw1, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 401
    client.cookies.clear()
    client.cookies.set("refresh_token", other, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 200


def test_logout_requires_bearer(client, make_operator):
    make_operator()
    login(client)
    r = client.post("/api/v1/auth/logout", headers=CSRF)
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_TOKEN_MISSING"


def test_logout_cannot_revoke_another_operators_token(client, make_operator, db):
    make_operator()
    make_operator(email="victim@example.test")
    login(client, email="victim@example.test")
    victim_raw = client.cookies.get("refresh_token", path="/api/v1/auth")
    client.cookies.clear()
    mine = login(client)
    client.cookies.set("refresh_token", victim_raw, path="/api/v1/auth")
    assert client.post("/api/v1/auth/logout", headers={**bearer(mine), **CSRF}).status_code == 204
    victim_row = db.scalar(
        select(RefreshToken)
        .join(OperatorAccount)
        .where(OperatorAccount.email == "victim@example.test")
    )
    assert victim_row.revoked_at is None


def test_inactive_account_cannot_refresh_or_use_existing_access_token(client, make_operator, db):
    make_operator()
    r = login(client)
    db.execute(text("UPDATE operator_account SET is_active = false"))
    db.commit()
    me = client.get("/api/v1/auth/me", headers=bearer(r))
    assert me.status_code == 401 and me.json()["error"]["code"] == "AUTH_TOKEN_INVALID"
    ref = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert ref.status_code == 401 and ref.json()["error"]["code"] == "AUTH_REFRESH_INVALID"


def test_role_comes_from_db_not_token_claims(client, make_operator, db):
    make_operator(role="admin")
    r = login(client)
    db.execute(text("UPDATE operator_account SET role = 'viewer'"))
    db.commit()
    assert client.get("/api/v1/auth/me", headers=bearer(r)).json()["role"] == "viewer"
    assert client.get("/_t/role/admin", headers=bearer(r)).status_code == 403


def test_token_for_deleted_operator_rejected(client, make_operator, db):
    make_operator()
    r = login(client)
    db.execute(text("DELETE FROM refresh_token"))
    db.execute(text("DELETE FROM operator_account"))
    db.commit()
    assert client.get("/api/v1/auth/me", headers=bearer(r)).status_code == 401


def test_login_throttling(client, make_operator):
    make_operator()
    for _ in range(5):
        assert login(client, password="wrong-password-xx").status_code == 401
    r = login(client, password="wrong-password-xx")
    assert r.status_code == 429 and r.json()["error"]["code"] == "AUTH_RATE_LIMITED"
    assert int(r.headers["Retry-After"]) > 0
    # even the right password is refused while blocked
    assert login(client).status_code == 429
    # other email from same IP is a separate key
    make_operator(email="b@example.test")
    assert login(client, email="b@example.test").status_code == 200


def test_successful_login_resets_failure_count(client, make_operator):
    make_operator()
    for _ in range(4):
        login(client, password="wrong-password-xx")
    assert login(client).status_code == 200
    for _ in range(4):
        assert login(client, password="wrong-password-xx").status_code == 401


def test_login_response_never_exposes_hash(client, make_operator, db):
    make_operator()
    h = db.scalar(select(OperatorAccount.password_hash))
    r = login(client)
    assert h not in r.text and h not in r.headers.get("set-cookie", "")


def test_concurrent_refresh_with_one_cookie_one_winner_no_cascade(app, make_operator, db):
    """Two tabs refreshing at the same instant with the same cookie (real concurrency).

    Exactly one rotation succeeds; the loser gets a plain 401 (not REUSED), no session is
    revoked beyond the rotated token, and the winner's new cookie keeps working.
    """
    import threading

    from fastapi.testclient import TestClient

    make_operator()
    with TestClient(app) as seed:
        login(seed)
        raw = seed.cookies.get("refresh_token", path="/api/v1/auth")
    barrier = threading.Barrier(2)
    results: list = []
    errors: list = []

    def worker():
        try:
            with TestClient(app) as c:
                c.cookies.set("refresh_token", raw, path="/api/v1/auth")
                barrier.wait()
                r = c.post("/api/v1/auth/refresh", headers=CSRF)
                set_cookie = r.headers.get("set-cookie", "")
                new = set_cookie.split("refresh_token=")[1].split(";")[0] if set_cookie else None
                code = None if r.status_code == 200 else r.json()["error"]["code"]
                results.append((r.status_code, code, new))
        except Exception as exc:  # surface thread failures instead of losing them
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    statuses = sorted(r[0] for r in results)
    assert statuses == [200, 401], results
    loser = next(r for r in results if r[0] == 401)
    assert loser[1] == "AUTH_REFRESH_INVALID"
    winner_cookie = next(r for r in results if r[0] == 200)[2]
    db.expire_all()
    active = db.scalar(
        select(text("count(*)")).select_from(RefreshToken).where(RefreshToken.revoked_at.is_(None))
    )
    assert active == 1  # only the winner's new token is live; nothing was cascaded
    with TestClient(app) as c:
        c.cookies.set("refresh_token", winner_cookie, path="/api/v1/auth")
        assert c.post("/api/v1/auth/refresh", headers=CSRF).status_code == 200


def test_grace_window_gives_attacker_nothing(client, make_operator, db):
    """Replaying a just-rotated token inside the grace window must never mint a token."""
    make_operator()
    login(client)
    old = client.cookies.get("refresh_token", path="/api/v1/auth")
    client.post("/api/v1/auth/refresh", headers=CSRF)
    before = db.scalar(select(text("count(*)")).select_from(RefreshToken))
    client.cookies.clear()
    client.cookies.set("refresh_token", old, path="/api/v1/auth")
    for _ in range(3):
        r = client.post("/api/v1/auth/refresh", headers=CSRF)
        assert r.status_code == 401 and "access_token" not in r.text
    db.expire_all()
    assert db.scalar(select(text("count(*)")).select_from(RefreshToken)) == before
