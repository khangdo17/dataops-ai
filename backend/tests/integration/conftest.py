"""Integration fixtures: real PostgreSQL via DATABASE_URL.

Each test session works inside its own throwaway schema (search_path), so pointing
DATABASE_URL at any database never touches existing tables. If DATABASE_URL is unset the
tests skip with a reason, unless REQUIRE_DB_TESTS=1, in which case they fail.
"""

from __future__ import annotations

import os
import uuid

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from dataops_ai.api.app import create_app
from dataops_ai.api.auth.security import require_role, require_scope
from dataops_ai.api.config import Settings
from dataops_ai.bootstrap import create_operator
from dataops_ai.data_plane.migration_runner import alembic_config
from tests.conftest import STRONG_PASSWORD, TEST_JWT_SECRET


def _base_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        msg = "DATABASE_URL is not set; integration tests need a real PostgreSQL"
        if os.environ.get("REQUIRE_DB_TESTS") == "1":
            pytest.fail(msg + " (REQUIRE_DB_TESTS=1)", pytrace=False)
        pytest.skip(msg)
    return url


def _url_in_schema(base: str, schema: str) -> str:
    return (
        make_url(base)
        .update_query_dict({"options": f"-csearch_path={schema}"})
        .render_as_string(hide_password=False)
    )


@pytest.fixture(scope="session")
def schema_factory():
    base = _base_url()
    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    created: list[str] = []

    def make() -> str:
        name = f"dataops_test_{uuid.uuid4().hex[:12]}"
        with admin.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA "{name}"'))
        created.append(name)
        return _url_in_schema(base, name)

    yield make
    with admin.connect() as conn:
        for name in created:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))
    admin.dispose()


@pytest.fixture(scope="session")
def migrated_url(schema_factory) -> str:
    from alembic import command

    url = schema_factory()
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
def clean_db(migrated_url):
    engine = create_engine(migrated_url)
    with engine.begin() as conn:
        tables = (
            conn.execute(
                text(
                    "select quote_ident(tablename) from pg_tables "
                    "where schemaname = current_schema() and tablename <> 'alembic_version'"
                )
            )
            .scalars()
            .all()
        )
        if tables:  # generic: every migrated table, so later phases need no edits here
            conn.execute(text("TRUNCATE " + ", ".join(tables) + " CASCADE"))
    yield migrated_url
    engine.dispose()


def make_settings(url: str, **overrides) -> Settings:
    kwargs = dict(
        app_env="test",
        database_url=url,
        jwt_secret=TEST_JWT_SECRET,
        cookie_secure=False,
        cors_allowed_origins="http://localhost:3000",
    )
    kwargs.update(overrides)
    return Settings(**kwargs)


def _test_router() -> APIRouter:
    r = APIRouter(prefix="/_t")
    for role in ("viewer", "operator", "admin"):

        def handler(_op=Depends(require_role(role))):
            return {"ok": True}

        r.add_api_route(f"/role/{role}", handler, methods=["GET"])

    def recovery(_op=Depends(require_scope("recovery:execute"))):
        return {"ok": True}

    r.add_api_route("/scope/recovery", recovery, methods=["GET"])
    return r


@pytest.fixture
def app(clean_db):
    app = create_app(make_settings(clean_db))
    app.include_router(_test_router())
    yield app
    app.state.engine.dispose()


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def db(app):
    factory = sessionmaker(app.state.engine, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture
def make_operator(app):
    def make(
        email="op@example.test",
        role="viewer",
        password=STRONG_PASSWORD,
        recovery=False,
        active=True,
    ):
        with app.state.session_factory() as s:
            acct = create_operator(
                s, email=email, password=password, role=role, recovery_execute=recovery
            )
            if not active:
                acct.is_active = False
                s.commit()
            return acct.id

    return make


def login(client, email="op@example.test", password=STRONG_PASSWORD):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def bearer(resp) -> dict[str, str]:
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


CSRF = {"X-DataOps-CSRF": "1"}
