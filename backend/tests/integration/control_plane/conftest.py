# ruff: noqa: E501
"""Fixtures for control-plane integration tests (real PostgreSQL, synthetic data only)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from dataops_ai.control_plane.detection.runner import DetectionSummary, run_detection
from dataops_ai.data_plane import registry_cli

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
OPERATOR = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
OPERATOR_B = uuid.UUID("00000000-0000-0000-0000-0000000000bb")


class CP:
    def __init__(self, url, engine, factory, ids):
        self.url, self.engine, self.factory, self.ids = url, engine, factory, ids
        self.n = 0
        self.base = NOW

    # -- raw helpers
    def q(self, sql, **p):
        with self.engine.begin() as c:
            res = c.execute(text(sql), p)
            return res.all() if res.returns_rows else []

    def scalar(self, sql, **p):
        with self.engine.begin() as c:
            return c.execute(text(sql), p).scalar()

    def poll(self, slug="air_quality", *, failures=0, last_ok="recent"):
        if last_ok == "recent":
            last_ok = self.base - timedelta(minutes=5)
        self.q(
            "update sync_state set consecutive_poll_failures=:f, last_successful_poll_at=:l "
            "where pipeline_id=:p",
            f=failures,
            l=last_ok,
            p=self.ids[slug],
        )

    def run(self, status, age_h, *, slug="air_quality", raw=None, ended=True, ext=None):
        self.n += 1
        rid = uuid.uuid4()
        started = self.base - timedelta(hours=age_h)
        self.q(
            "insert into pipeline_run (id, pipeline_id, is_simulated, external_run_key, external_id,"
            " started_at, ended_at, raw_status, normalized_status, source_payload, content_hash)"
            " values (:id, :p, false, :k, :e, :s, :en, :r, :n, cast(:pl as jsonb), 'h')",
            id=rid,
            p=self.ids[slug],
            k=f"k{self.n}-{rid}",
            e=ext,
            s=started,
            en=started + timedelta(minutes=5) if ended else None,
            r=raw or status,
            n=status,
            pl=json.dumps({}),
        )
        return rid

    def set_status(self, rid, status):
        """Later sync cycle rewrites the normalized status (raw_status keeps its value)."""
        self.q("update pipeline_run set normalized_status=:s where id=:i", s=status, i=rid)

    def quiet_freshness(self, slug="air_quality"):
        """Drop the fixture's fresh success and disable freshness noise for streak tests."""
        self.q("delete from pipeline_run where pipeline_id=:p", p=self.ids[slug])
        self.q(
            "update pipeline set freshness_threshold_seconds=99999999 where id=:p", p=self.ids[slug]
        )

    def fresh_success(self, slug="air_quality"):
        return self.run("succeeded", 0.2, slug=slug)

    def tick(self, now=None) -> DetectionSummary:
        at = now or self.base
        return run_detection(self.factory, lambda: at)

    def incidents(self, slug="air_quality", type_=None):
        rows = self.q(
            "select i.id, i.type, i.lifecycle_state, i.status, i.severity, i.dedup_key,"
            " i.condition_cleared_at, i.evidence from incident i join pipeline p on p.id=i.pipeline_id"
            " where p.slug=:s and (cast(:t as text) is null or i.type=:t) order by i.created_at, i.id",
            s=slug,
            t=type_,
        )
        return rows

    def events(self, incident_id):
        return [
            r[0]
            for r in self.q(
                "select event_type from incident_event where incident_id=:i order by seq",
                i=incident_id,
            )
        ]

    def totals(self):
        return (
            self.scalar("select count(*) from incident"),
            self.scalar("select count(*) from incident_event"),
        )

    def check_invariants(self):
        """State/event consistency + uniqueness, as read from the database."""
        dup = self.q(
            "select pipeline_id, type, dedup_key from incident group by 1,2,3 having count(*) > 1"
        )
        assert dup == []
        no_detected = self.q(
            "select i.id from incident i where (select count(*) from incident_event e"
            " where e.incident_id=i.id and e.event_type='detected') <> 1"
        )
        assert no_detected == []
        mismatched = self.q(
            "select i.id, i.lifecycle_state, e.to_state from incident i join lateral ("
            " select to_state from incident_event where incident_id=i.id and to_state is not null"
            " and event_type in ('detected','reopened','resolved','closed_no_action')"
            " order by seq desc limit 1) e on true"
            " where e.to_state <> i.lifecycle_state"
        )
        assert mismatched == []
        open_eps = self.q(
            "select pipeline_id, type from incident where type in ('freshness_sla_breach',"
            "'run_partial_streak','connector_unavailable') and lifecycle_state not in"
            " ('resolved','closed_no_action') and condition_cleared_at is null"
            " group by 1,2 having count(*) > 1"
        )
        assert open_eps == []


@pytest.fixture
def cp(clean_db):
    engine = create_engine(clean_db, pool_size=20, max_overflow=20)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as s, s.begin():
        registry_cli.run(s, "seed", {}, out=lambda *_: None)
    with engine.connect() as probe:  # closed explicitly: a leaked open txn blocks the next TRUNCATE
        ids = {r[0]: r[1] for r in probe.execute(text("select slug, id from pipeline"))}
    with engine.begin() as c:
        c.execute(
            text(
                "insert into operator_account (id, email, password_hash, role) values "
                "(:a, 'a@example.test', 'x', 'operator'), (:b, 'b@example.test', 'x', 'operator')"
            ),
            {"a": OPERATOR, "b": OPERATOR_B},
        )
        # fresh polls, no freshness breach by default
        c.execute(
            text("update sync_state set last_successful_poll_at=:l, consecutive_poll_failures=0"),
            {"l": NOW - timedelta(minutes=5)},
        )
        c.execute(text("update pipeline set created_at=:c"), {"c": NOW - timedelta(days=30)})
    c = CP(clean_db, engine, factory, ids)
    c.fresh_success("air_quality")
    c.fresh_success("market_pulse")
    yield c
    engine.dispose()
