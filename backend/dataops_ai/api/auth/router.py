"""/api/v1/auth/{login,refresh,logout,me} (frozen contract: docs/PHASE1_CONTRACT.md section 4)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dataops_ai.api.auth.passwords import dummy_hash, verify_password
from dataops_ai.api.auth.schemas import LoginRequest, MeResponse, TokenResponse
from dataops_ai.api.auth.security import (
    Operator,
    get_db,
    require_csrf_header,
    require_role,
)
from dataops_ai.api.auth.tokens import (
    hash_refresh_token,
    issue_access_token,
    new_refresh_token,
)
from dataops_ai.api.config import Settings
from dataops_ai.api.errors import AppError
from dataops_ai.data_plane.repository import auth as auth_repo

logger = logging.getLogger("dataops_ai.api.auth")

REFRESH_COOKIE = "refresh_token"
# Window in which replaying a just-rotated token is treated as a benign concurrent refresh.
REFRESH_REUSE_GRACE_SECONDS = 10
COOKIE_PATH = "/api/v1/auth"

router = APIRouter(prefix="/auth", tags=["auth"])


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _set_refresh_cookie(response: Response, raw: str, settings: Settings) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        raw,
        max_age=settings.refresh_token_ttl_days * 86400,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )


def _issue_session(
    session: Session,
    request: Request,
    response: Response,
    account,
    *,
    rotated_from_id=None,
) -> TokenResponse:
    settings = _settings(request)
    now = datetime.now(UTC)
    raw = new_refresh_token()
    auth_repo.add_refresh_token(
        session,
        operator_account_id=account.id,
        token_hash=hash_refresh_token(raw),
        issued_at=now,
        expires_at=now + timedelta(days=settings.refresh_token_ttl_days),
        rotated_from_id=rotated_from_id,
        created_from_ip=_client_ip(request),
    )
    access = issue_access_token(
        secret=settings.jwt_secret,
        operator_id=account.id,
        role=account.role,
        recovery_execute_scope=account.recovery_execute_scope,
        ttl_seconds=settings.access_token_ttl_seconds,
        now=now,
    )
    session.commit()
    _set_refresh_cookie(response, raw, settings)
    return TokenResponse(access_token=access, expires_in=settings.access_token_ttl_seconds)


def _invalid_credentials() -> AppError:
    return AppError(401, "AUTH_INVALID_CREDENTIALS", "Invalid email or password.")


@router.post("/login", response_model=TokenResponse)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_db),
) -> TokenResponse:
    throttle = request.app.state.throttle
    email = body.email.strip().lower()
    key = throttle.key(email, _client_ip(request))
    wait = throttle.retry_after(key)
    if wait:
        raise AppError(
            429,
            "AUTH_RATE_LIMITED",
            "Too many failed login attempts. Try again later.",
            {"retry_after_seconds": wait},
            headers={"Retry-After": str(wait)},
        )
    account = auth_repo.get_operator_by_email(session, email)
    # Always run one argon2 verification so unknown emails cost about the same.
    hash_to_check = account.password_hash if account is not None else dummy_hash()
    password_ok = verify_password(hash_to_check, body.password)
    if account is None or not account.is_active or not password_ok:
        throttle.record_failure(key)
        logger.info("login failed")
        raise _invalid_credentials()
    throttle.reset(key)
    return _issue_session(session, request, response, account)


@router.post("/refresh", response_model=TokenResponse, dependencies=[Depends(require_csrf_header)])
def refresh(
    request: Request,
    response: Response,
    session: Session = Depends(get_db),
) -> TokenResponse:
    raw = request.cookies.get(REFRESH_COOKIE)
    if not raw:
        raise AppError(401, "AUTH_REFRESH_INVALID", "Refresh token is missing or invalid.")
    now = datetime.now(UTC)
    row = auth_repo.get_refresh_token_for_update(session, hash_refresh_token(raw))
    if row is None:
        raise AppError(401, "AUTH_REFRESH_INVALID", "Refresh token is missing or invalid.")
    if row.revoked_at is not None:
        child = auth_repo.get_rotation_child(session, row.id)
        if child is None:
            # Revoked by logout (or an earlier family revocation), never rotated: not evidence
            # of theft. Plain failure, no cascade.
            raise AppError(401, "AUTH_REFRESH_INVALID", "Refresh token is missing or invalid.")
        if now - child.issued_at <= timedelta(seconds=REFRESH_REUSE_GRACE_SECONDS):
            # Concurrent refresh (e.g. two tabs loading at once) racing the same cookie. No new
            # token is issued here, so the grace window costs nothing security-wise.
            raise AppError(401, "AUTH_REFRESH_INVALID", "Refresh token is missing or invalid.")
        # A rotated-away token replayed after the grace window: assume theft, revoke the family.
        auth_repo.revoke_all_active_tokens(session, row.operator_account_id, now)
        session.commit()
        logger.warning("refresh token reuse detected")
        raise AppError(
            401, "AUTH_REFRESH_REUSED", "Refresh token was already used; sessions revoked."
        )
    if row.expires_at <= now:
        raise AppError(401, "AUTH_REFRESH_INVALID", "Refresh token is missing or invalid.")
    account = auth_repo.get_operator_by_id(session, row.operator_account_id)
    if account is None or not account.is_active:
        raise AppError(401, "AUTH_REFRESH_INVALID", "Refresh token is missing or invalid.")
    row.revoked_at = now
    try:
        return _issue_session(session, request, response, account, rotated_from_id=row.id)
    except IntegrityError:  # pragma: no cover - astronomically unlikely hash collision
        session.rollback()
        raise AppError(
            401, "AUTH_REFRESH_INVALID", "Refresh token is missing or invalid."
        ) from None


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    operator: Operator = Depends(require_role("viewer")),
    _csrf: None = Depends(require_csrf_header),
    session: Session = Depends(get_db),
) -> Response:
    settings = _settings(request)
    raw = request.cookies.get(REFRESH_COOKIE)
    if raw:
        row = auth_repo.get_refresh_token_for_update(session, hash_refresh_token(raw))
        # Only revoke a token that belongs to the authenticated operator.
        if row is not None and row.operator_account_id == operator.id and row.revoked_at is None:
            row.revoked_at = datetime.now(UTC)
            session.commit()
    response = Response(status_code=204)
    _clear_refresh_cookie(response, settings)
    return response


@router.get("/me", response_model=MeResponse)
def me(operator: Operator = Depends(require_role("viewer"))) -> MeResponse:
    return MeResponse(
        id=operator.id,
        email=operator.email,
        role=operator.role,
        recovery_execute_scope=operator.recovery_execute_scope,
    )
