"""Operator creation shared by the CLI and the container bootstrap."""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from dataops_ai.api.auth.passwords import hash_password
from dataops_ai.data_plane.models import ROLES, OperatorAccount
from dataops_ai.data_plane.repository import auth as auth_repo

MIN_PASSWORD_LENGTH = 12
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class OperatorError(ValueError):
    pass


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    if not _EMAIL.match(email) or len(email) > 320:
        raise OperatorError("invalid email address")
    return email


def create_operator(
    session: Session, *, email: str, password: str, role: str, recovery_execute: bool = False
) -> OperatorAccount:
    email = normalize_email(email)
    if role not in ROLES:
        raise OperatorError(f"role must be one of {', '.join(ROLES)}")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise OperatorError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if recovery_execute and role != "admin":
        raise OperatorError("--recovery-execute requires role admin")
    if auth_repo.get_operator_by_email(session, email) is not None:
        raise OperatorError("an operator with that email already exists")
    account = auth_repo.create_operator(
        session,
        email=email,
        password_hash=hash_password(password),
        role=role,
        recovery_execute_scope=recovery_execute,
    )
    session.commit()
    return account


def bootstrap_admin(session: Session, email: str | None, password: str | None) -> str:
    """Idempotent, never overwrites. Returns 'skipped', 'exists' or 'created'."""
    if not email or not password:
        return "skipped"
    if auth_repo.get_operator_by_email(session, normalize_email(email)) is not None:
        return "exists"
    create_operator(session, email=email, password=password, role="admin", recovery_execute=False)
    return "created"
