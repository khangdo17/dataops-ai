import base64
import json
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from dataops_ai.api.auth import tokens
from dataops_ai.api.auth.tokens import TokenExpired, TokenInvalid, scopes_for, verify_access_token

SECRET = "t3st-only-Zk9qLw2VxR7mPb4Nc8Ye1HdGf6UsA0Tj"
OP = uuid.uuid4()


def _issue(**kw):
    args = dict(
        secret=SECRET, operator_id=OP, role="viewer", recovery_execute_scope=False, ttl_seconds=60
    )
    args.update(kw)
    return tokens.issue_access_token(**args)


def _claims(**over):
    now = datetime.now(UTC)
    base = {
        "sub": str(OP),
        "exp": int((now + timedelta(seconds=60)).timestamp()),
        "iat": int(now.timestamp()),
        "typ": "access",
    }
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def test_roundtrip_and_claims():
    token = _issue(role="admin", recovery_execute_scope=True)
    assert verify_access_token(token, SECRET).sub == OP
    claims = jwt.decode(token, SECRET, algorithms=["HS256"])
    assert claims["typ"] == "access"
    assert claims["scope"] == ["recovery:execute"]
    assert claims["jti"]
    assert {"iat", "exp", "role"} <= claims.keys()


def test_expired():
    token = _issue(now=datetime.now(UTC) - timedelta(hours=1))
    with pytest.raises(TokenExpired):
        verify_access_token(token, SECRET)


def test_tampered_payload_rejected():
    head, payload, sig = _issue().split(".")
    data = json.loads(base64.urlsafe_b64decode(payload + "=="))
    data["role"] = "admin"
    forged = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    with pytest.raises(TokenInvalid):
        verify_access_token(f"{head}.{forged}.{sig}", SECRET)


def test_wrong_secret_rejected():
    with pytest.raises(TokenInvalid):
        verify_access_token(_issue(), "another-secret-another-secret-0123456789")


def test_alg_none_rejected():
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    token = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(_claims())}."
    with pytest.raises(TokenInvalid):
        verify_access_token(token, SECRET)


def test_wrong_alg_rejected():
    token = jwt.encode(_claims(), SECRET, algorithm="HS512")
    with pytest.raises(TokenInvalid):
        verify_access_token(token, SECRET)


@pytest.mark.parametrize("missing", ["exp", "sub", "typ"])
def test_required_claims(missing):
    token = jwt.encode(_claims(**{missing: None}), SECRET, algorithm="HS256")
    with pytest.raises(TokenInvalid):
        verify_access_token(token, SECRET)


def test_wrong_typ_rejected():
    token = jwt.encode(_claims(typ="refresh"), SECRET, algorithm="HS256")
    with pytest.raises(TokenInvalid):
        verify_access_token(token, SECRET)


def test_non_uuid_sub_rejected():
    token = jwt.encode(_claims(sub="not-a-uuid"), SECRET, algorithm="HS256")
    with pytest.raises(TokenInvalid):
        verify_access_token(token, SECRET)


def test_garbage_rejected():
    with pytest.raises(TokenInvalid):
        verify_access_token("abc.def.ghi", SECRET)


@pytest.mark.parametrize(
    ("role", "flag", "expected"),
    [
        ("admin", True, ["recovery:execute"]),
        ("admin", False, []),
        ("operator", True, []),
        ("viewer", True, []),
    ],
)
def test_scopes_for(role, flag, expected):
    assert scopes_for(role, flag) == expected


def test_refresh_token_entropy_and_hash():
    a, b = tokens.new_refresh_token(), tokens.new_refresh_token()
    assert a != b
    assert len(base64.urlsafe_b64decode(a + "==")) >= 32
    h = tokens.hash_refresh_token(a)
    assert len(h) == 64 and a not in h
    assert h == tokens.hash_refresh_token(a)
