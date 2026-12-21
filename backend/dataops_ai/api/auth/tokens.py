"""Access-token (JWT HS256) issue/verify and opaque refresh-token helpers."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

ALGORITHM = "HS256"
ACCESS_TYP = "access"


class TokenExpired(Exception):
    pass


class TokenInvalid(Exception):
    pass


@dataclass(frozen=True)
class AccessClaims:
    sub: uuid.UUID
    exp: int


def scopes_for(role: str, recovery_execute_scope: bool) -> list[str]:
    return ["recovery:execute"] if (role == "admin" and recovery_execute_scope) else []


def issue_access_token(
    *,
    secret: str,
    operator_id: uuid.UUID,
    role: str,
    recovery_execute_scope: bool,
    ttl_seconds: int,
    now: datetime | None = None,
) -> str:
    now = now or datetime.now(UTC)
    payload = {
        "sub": str(operator_id),
        "role": role,
        "scope": scopes_for(role, recovery_execute_scope),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
        "jti": uuid.uuid4().hex,
        "typ": ACCESS_TYP,
    }
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def verify_access_token(token: str, secret: str) -> AccessClaims:
    """Pins the algorithm; requires exp, sub, typ. Role/scope claims are NOT trusted."""
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            options={"require": ["exp", "sub", "typ"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpired from exc
    except jwt.InvalidTokenError as exc:
        raise TokenInvalid from exc
    if claims.get("typ") != ACCESS_TYP:
        raise TokenInvalid
    try:
        sub = uuid.UUID(str(claims["sub"]))
    except ValueError as exc:
        raise TokenInvalid from exc
    return AccessClaims(sub=sub, exp=int(claims["exp"]))


def new_refresh_token() -> str:
    return secrets.token_urlsafe(32)  # 256 bits of entropy


def hash_refresh_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
