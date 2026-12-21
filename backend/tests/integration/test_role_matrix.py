import pytest

from tests.integration.conftest import bearer, login

ROUTES = ["/_t/role/viewer", "/_t/role/operator", "/_t/role/admin", "/_t/scope/recovery"]
# (role, recovery flag) -> routes allowed
EXPECTED = {
    ("viewer", False): {"/_t/role/viewer"},
    ("operator", False): {"/_t/role/viewer", "/_t/role/operator"},
    ("admin", False): {"/_t/role/viewer", "/_t/role/operator", "/_t/role/admin"},
    ("admin", True): set(ROUTES),
}


@pytest.mark.parametrize(("role", "flag"), list(EXPECTED))
def test_matrix(client, make_operator, role, flag):
    make_operator(role=role, recovery=flag)
    headers = bearer(login(client))
    for route in ROUTES:
        r = client.get(route, headers=headers)
        if route in EXPECTED[(role, flag)]:
            assert r.status_code == 200, (role, flag, route)
        else:
            assert r.status_code == 403, (role, flag, route)
            assert r.json()["error"]["code"] == "AUTH_FORBIDDEN"


def test_operator_with_flag_in_db_still_lacks_scope(client, make_operator, db):
    from sqlalchemy import text

    make_operator(role="operator")
    db.execute(text("UPDATE operator_account SET recovery_execute_scope = true"))
    db.commit()
    headers = bearer(login(client))
    assert client.get("/_t/scope/recovery", headers=headers).status_code == 403


def test_unauthenticated_gets_401_on_every_protected_route(client):
    for route in ROUTES:
        r = client.get(route)
        assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_TOKEN_MISSING"
