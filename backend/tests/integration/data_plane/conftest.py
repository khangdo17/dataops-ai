"""Fixtures for data-plane integration tests (real PostgreSQL via the shared clean_db)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from dataops_ai.data_plane import registry_cli
from dataops_ai.data_plane.collectors.base import ConnectorTarget
from dataops_ai.data_plane.collectors.fixture import FixtureConnector
from dataops_ai.data_plane.sync import SyncEngine, SyncLimits

FIXED_NOW = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
AQ = "air_quality_pipeline_runs"
MP = "pipeline_runs"


class ScriptedConnector(FixtureConnector):
    """FixtureConnector plus fault/latency injection. Still zero network."""

    def __init__(self, rows_by_table=None):
        super().__init__(rows_by_table)
        self.calls: list[tuple[str, str]] = []
        self.before_call = None  # callable(kind, target) -> may raise or block
        self.fail_with: Exception | None = None
        self.fail_times = 0

    def _gate(self, kind, target):
        self.calls.append((kind, target.slug))
        if self.before_call:
            self.before_call(kind, target)
        if self.fail_with is not None and self.fail_times != 0:
            if self.fail_times > 0:
                self.fail_times -= 1
            raise self.fail_with

    def fetch_runs_after(self, target: ConnectorTarget, after_id, limit):
        self._gate("after", target)
        return super().fetch_runs_after(target, after_id, limit)

    def fetch_runs_by_keys(self, target, keys):
        self._gate("keys", target)
        return super().fetch_runs_by_keys(target, keys)

    def fetch_runs_since(self, target, since, after_id, limit):
        self._gate("since", target)
        return super().fetch_runs_since(target, since, after_id, limit)


@dataclass
class DP:
    url: str
    engine: object
    factory: sessionmaker
    ids: dict
    sleeps: list

    def sync(self, connector=None, *, limits=None, now=FIXED_NOW) -> SyncEngine:
        return SyncEngine(
            lock_engine=self.engine,
            session_factory=self.factory,
            connector=connector or ScriptedConnector(),
            limits=limits or SyncLimits(),
            now=lambda: now,
            sleep=self.sleeps.append,
        )

    def q(self, sql: str, **params):
        with self.engine.begin() as c:
            return c.execute(text(sql), params).all()

    def scalar(self, sql: str, **params):
        with self.engine.begin() as c:
            return c.execute(text(sql), params).scalar()

    def run_rows(self, slug: str) -> dict:
        rows = self.q(
            "select r.external_run_key, r.raw_status, r.normalized_status, r.content_hash, "
            "r.synced_at, r.last_applied_cycle_seq, r.source_payload::text, r.error_summary "
            "from pipeline_run r join pipeline p on p.id = r.pipeline_id where p.slug = :s",
            s=slug,
        )
        return {r[0]: r[1:] for r in rows}

    def sync_state(self, slug: str):
        return self.q(
            "select s.last_seen_external_id, s.next_cycle_seq, s.connector_health, "
            "s.consecutive_poll_failures, s.last_successful_poll_at, s.last_poll_error, "
            "s.last_poll_status, s.collector_lock_held_until, s.open_run_watch_list, "
            "s.last_reconciliation_at from sync_state s join pipeline p on p.id = s.pipeline_id "
            "where p.slug = :s",
            s=slug,
        )[0]


@pytest.fixture
def dp(clean_db):
    engine = create_engine(clean_db, pool_size=16, max_overflow=16)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as s, s.begin():
        registry_cli.run(s, "seed", {}, out=lambda *_: None)
    ids = {r[0]: r[1] for r in _rows(engine, "select slug, id from pipeline")}
    yield DP(clean_db, engine, factory, ids, [])
    engine.dispose()


def _rows(engine, sql):
    with engine.begin() as c:
        return c.execute(text(sql)).all()
