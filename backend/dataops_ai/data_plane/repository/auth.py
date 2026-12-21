"""Auth persistence: operator accounts and refresh tokens."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import OperatorAccount, RefreshToken


def get_operator_by_email(session: Session, email: str) -> OperatorAccount | None:
    return session.scalar(select(OperatorAccount).where(OperatorAccount.email == email))


def get_operator_by_id(session: Session, operator_id: uuid.UUID) -> OperatorAccount | None:
    return session.get(OperatorAccount, operator_id)


def create_operator(
    session: Session,
    *,
    email: str,
    password_hash: str,
    role: str,
    recovery_execute_scope: bool = False,
) -> OperatorAccount:
    account = OperatorAccount(
        email=email,
        password_hash=password_hash,
        role=role,
        recovery_execute_scope=recovery_execute_scope,
    )
    session.add(account)
    session.flush()
    return account


def add_refresh_token(
    session: Session,
    *,
    operator_account_id: uuid.UUID,
    token_hash: str,
    issued_at: datetime,
    expires_at: datetime,
    rotated_from_id: uuid.UUID | None = None,
    created_from_ip: str | None = None,
) -> RefreshToken:
    row = RefreshToken(
        operator_account_id=operator_account_id,
        token_hash=token_hash,
        issued_at=issued_at,
        expires_at=expires_at,
        rotated_from_id=rotated_from_id,
        created_from_ip=created_from_ip,
    )
    session.add(row)
    session.flush()
    return row


def get_refresh_token_for_update(session: Session, token_hash: str) -> RefreshToken | None:
    """Row-lock the token so concurrent rotations of the same token serialize."""
    return session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
    )


def get_refresh_token(session: Session, token_hash: str) -> RefreshToken | None:
    return session.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))


def revoke_all_active_tokens(
    session: Session, operator_account_id: uuid.UUID, now: datetime
) -> int:
    result = session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.operator_account_id == operator_account_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    return result.rowcount or 0


def get_rotation_child(session: Session, token_id: uuid.UUID) -> RefreshToken | None:
    """Token issued when `token_id` was rotated; None if it was revoked by logout/family revoke."""
    return session.scalar(select(RefreshToken).where(RefreshToken.rotated_from_id == token_id))
