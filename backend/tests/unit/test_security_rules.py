import uuid

import pytest

from dataops_ai.api.auth.security import Operator, require_role, require_scope
from dataops_ai.api.errors import AppError


def _op(role, flag=False):
    return Operator(id=uuid.uuid4(), email="a@b.co", role=role, recovery_execute_scope=flag)


@pytest.mark.parametrize(
    ("minimum", "role", "allowed"),
    [
        ("viewer", "viewer", True),
        ("viewer", "operator", True),
        ("viewer", "admin", True),
        ("operator", "viewer", False),
        ("operator", "operator", True),
        ("operator", "admin", True),
        ("admin", "viewer", False),
        ("admin", "operator", False),
        ("admin", "admin", True),
    ],
)
def test_role_hierarchy(minimum, role, allowed):
    dep = require_role(minimum)
    if allowed:
        assert dep(_op(role)).role == role
    else:
        with pytest.raises(AppError) as exc:
            dep(_op(role))
        assert exc.value.status_code == 403 and exc.value.code == "AUTH_FORBIDDEN"


@pytest.mark.parametrize(
    ("role", "flag", "allowed"),
    [
        ("admin", True, True),
        ("admin", False, False),
        ("operator", True, False),
        ("viewer", True, False),
    ],
)
def test_scope_rules(role, flag, allowed):
    dep = require_scope("recovery:execute")
    if allowed:
        dep(_op(role, flag))
    else:
        with pytest.raises(AppError) as exc:
            dep(_op(role, flag))
        assert exc.value.code == "AUTH_FORBIDDEN"


def test_unknown_role_or_scope_fails_at_definition():
    with pytest.raises(ValueError):
        require_role("root")
    with pytest.raises(ValueError):
        require_scope("recovery:everything")
