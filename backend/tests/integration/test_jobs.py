from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from dataops_ai.data_plane.models import RefreshToken
from dataops_ai.jobs import registry
from dataops_ai.jobs.maintenance import purge_expired_refresh_tokens
from dataops_ai.jobs.runner import lock_key, run_job

NOW = datetime.now(UTC)


@pytest.fixture
def engines(clean_db):
    engine = create_engine(clean_db)
    yield engine, sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


def _token(session, account_id, h, expires, parent=None):
    row = RefreshToken(
        operator_account_id=account_id,
        token_hash=h,
        issued_at=NOW - timedelta(days=9),
        expires_at=expires,
        rotated_from_id=parent,
    )
    session.add(row)
    session.flush()
    return row


def test_purge_deletes_only_long_expired_is_idempotent_and_detaches_children(
    engines, make_operator
):
    engine, factory = engines
    acct = make_operator()  # created via the app's own engine; same schema
    with factory() as s, s.begin():
        old = _token(s, acct, "h-old", NOW - timedelta(days=3))
        _token(s, acct, "h-child", NOW + timedelta(days=5), parent=old.id)  # survives
        _token(s, acct, "h-recent-expired", NOW - timedelta(hours=2))  # inside grace
    assert purge_expired_refresh_tokens(factory, now=NOW) == {"deleted": 1}
    with factory() as s:
        hashes = set(s.scalars(select(RefreshToken.token_hash)))
        assert hashes == {"h-child", "h-recent-expired"}
        assert (
            s.scalar(
                select(RefreshToken.rotated_from_id).where(RefreshToken.token_hash == "h-child")
            )
            is None
        )
    assert purge_expired_refresh_tokens(factory, now=NOW) == {"deleted": 0}  # re-run: no-op


def test_run_job_ok_and_unknown(engines):
    engine, factory = engines
    r = run_job("purge-expired-refresh-tokens", engine, factory)
    assert r.status == "ok" and r.detail == {"deleted": 0}
    with pytest.raises(KeyError):
        run_job("nope", engine, factory)


def test_concurrent_run_is_skipped_while_lock_held_then_runs(engines, monkeypatch):
    engine, factory = engines
    calls = []
    spec = registry.JobSpec("t-lock", lambda f: calls.append(1) or {"n": 1}, 5, "t")
    monkeypatch.setitem(registry.JOBS, "t-lock", spec)
    other = engine.connect()  # a competing trigger (e.g. a delayed GitHub run) holds the lock
    other.execute(text("select pg_advisory_lock(:k)"), {"k": lock_key("t-lock")})
    try:
        assert run_job("t-lock", engine, factory).status == "skipped_locked"
        assert calls == []
    finally:
        other.execute(text("select pg_advisory_unlock(:k)"), {"k": lock_key("t-lock")})
        other.close()
    assert run_job("t-lock", engine, factory).status == "ok" and calls == [1]


def test_failed_job_reports_failure_and_releases_lock(engines, monkeypatch):
    engine, factory = engines

    def boom(_f):
        raise RuntimeError("secret-looking detail must not leak")

    monkeypatch.setitem(registry.JOBS, "t-fail", registry.JobSpec("t-fail", boom, 5, "t"))
    r = run_job("t-fail", engine, factory)
    assert r.status == "failed" and r.detail == "RuntimeError"  # type name only
    with engine.connect() as c:  # lock is free again
        assert (
            c.execute(
                text("select pg_try_advisory_lock(:k)"), {"k": lock_key("t-fail")}
            ).scalar_one()
            is True
        )
        c.execute(text("select pg_advisory_unlock(:k)"), {"k": lock_key("t-fail")})


def test_app_lifespan_starts_scheduler_only_in_local_mode(clean_db):
    from fastapi.testclient import TestClient

    from dataops_ai.api.app import create_app
    from tests.integration.conftest import make_settings

    for mode, expect in (("off", False), ("external", False), ("local", True)):
        app = create_app(make_settings(clean_db, scheduler_mode=mode))
        with TestClient(app):
            assert (app.state.scheduler is not None) is expect
        app.state.engine.dispose()
