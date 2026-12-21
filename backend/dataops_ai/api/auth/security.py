"""Central authentication/authorization dependencies.

Every protected route declares its requirement via ``Depends(require_role(...))`` /
``Depends(require_scope(...))``; there are no per-handler ad-hoc role checks.
Role and scope are ALWAYS taken from the database row, never from token claims.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from dataops_ai.api.auth.tokens import TokenExpired, TokenInvalid, scopes_for, verify_access_token
from dataops_ai.api.errors import AppError
from dataops_ai.data_plane.repository import auth as auth_repo

ROLE_RANK = {"viewer": 0, "operator": 1, "admin": 2}
RECOVERY_EXECUTE_SCOPE = "recovery:execute"
CSRF_HEADER = "X-DataOps-CSRF"

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Operator:
    id: uuid.UUID
    email: str
    role: str
    recovery_execute_scope: bool

    @property
    def scopes(self) -> list[str]:
        return scopes_for(self.role, self.recovery_execute_scope)


def get_db(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def _unauthorized(code: str, message: str) -> AppError:
    return AppError(401, code, message, headers={"WWW-Authenticate": "Bearer"})


def get_current_operator(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    session: Session = Depends(get_db),
) -> Operator:
    if credentials is None:
        raise _unauthorized("AUTH_TOKEN_MISSING", "Authentication required.")
    try:
        claims = verify_access_token(credentials.credentials, request.app.state.settings.jwt_secret)
    except TokenExpired:
        raise _unauthorized("AUTH_TOKEN_EXPIRED", "Access token has expired.") from None
    except TokenInvalid:
        raise _unauthorized("AUTH_TOKEN_INVALID", "Access token is invalid.") from None
    row = auth_repo.get_operator_by_id(session, claims.sub)
    if row is None or not row.is_active:
        raise _unauthorized("AUTH_TOKEN_INVALID", "Access token is invalid.")
    return Operator(
        id=row.id,
        email=row.email,
        role=row.role,
        recovery_execute_scope=row.recovery_execute_scope,
    )


def require_role(minimum: str) -> Callable[..., Operator]:
    if minimum not in ROLE_RANK:
        raise ValueError(f"unknown role: {minimum}")

    def dependency(operator: Operator = Depends(get_current_operator)) -> Operator:
        if ROLE_RANK.get(operator.role, -1) < ROLE_RANK[minimum]:
            raise AppError(403, "AUTH_FORBIDDEN", "Insufficient role.", {"required_role": minimum})
        return operator

    return dependency


def require_scope(scope: str) -> Callable[..., Operator]:
    if scope != RECOVERY_EXECUTE_SCOPE:
        raise ValueError(f"unknown scope: {scope}")

    def dependency(operator: Operator = Depends(get_current_operator)) -> Operator:
        if scope not in operator.scopes:
            raise AppError(403, "AUTH_FORBIDDEN", "Insufficient scope.", {"required_scope": scope})
        return operator

    return dependency


def require_csrf_header(request: Request) -> None:
    if request.headers.get(CSRF_HEADER) != "1":
        raise AppError(403, "AUTH_CSRF_REQUIRED", f"Header {CSRF_HEADER}: 1 is required.")
