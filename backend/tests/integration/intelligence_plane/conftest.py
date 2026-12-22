# ruff: noqa: E501, S608
"""Fixtures for intelligence-plane integration tests (real PostgreSQL, synthetic data, no network)."""

from __future__ import annotations

import json
import socket
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from dataops_ai.data_plane import registry_cli

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
OPERATOR = uuid.UUID("00000000-0000-0000-0000-0000000000aa")

PIPE = (
    "insert into pipeline (slug, display_name, repo_url, supabase_project_ref, run_metadata_table,"
    " declared_schedule, declared_schedule_interval_seconds, job_timeout_seconds,"
    " has_run_id_correlator, freshness_threshold_seconds, is_simulated, created_at) values "
    "(:slug, 'x', 'r', 'p', 't', 'cron', 60, 60, false, 100, false, :c) returning id"
)
INC = (
    "insert into incident (pipeline_id, is_simulated, type, dedup_key, severity, status,"
    " lifecycle_state, detected_at, summary, evidence) values "
    "(:p, false, :type, :key, 'critical', 'open', 'detected', :now, 's', cast(:ev as jsonb))"
    " returning id"
)
EV = (
    "insert into incident_event (incident_id, is_simulated, actor, event_type, to_state)"
    " values (:i, false, 'system', 'detected', 'detected')"
)
INV = (
    "insert into investigation (incident_id, pipeline_id, is_simulated, status, outcome, provider,"
    " model, prompt_version, schema_version, corpus_version, evidence_snapshot_hash, cache_key,"
    " evidence, result, provider_calls, error_code) values "
    "(:i, :p, false, :status, :outcome, 'offline', 'offline-rules', 'p1', 's1', 'c', 'h', :key,"
    " cast(:evidence as jsonb), cast(:result as jsonb), :calls, :err) returning id"
)


_REAL_CONNECT = socket.socket.connect


def _guarded_connect(self, address):  # pragma: no cover - only fires on a violation
    host = address[0] if isinstance(address, tuple) else address
    if isinstance(host, str) and host not in ("127.0.0.1", "::1", "localhost") and "/" not in host:
        raise AssertionError(f"network access attempted in a no-network test: {address!r}")
    return _REAL_CONNECT(self, address)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


class IP:
    def __init__(self, url, engine, factory, ids):
        self.url, self.engine, self.factory, self.ids = url, engine, factory, ids
        self.n = 0

    def q(self, sql, **p):
        with self.engine.begin() as c:
            res = c.execute(text(sql), p)
            return res.all() if res.returns_rows else []

    def scalar(self, sql, **p):
        with self.engine.begin() as c:
            return c.execute(text(sql), p).scalar()

    def incident(self, slug="air_quality", type_="run_failed", evidence=None):
        self.n += 1
        with self.engine.begin() as c:
            iid = c.execute(
                text(INC),
                {
                    "p": self.ids[slug],
                    "type": type_,
                    "key": f"k{self.n}-{uuid.uuid4()}",
                    "now": NOW - timedelta(hours=1),
                    "ev": json.dumps(evidence or {}),
                },
            ).scalar_one()
            c.execute(text(EV), {"i": iid})
        return iid

    def investigation_raw(
        self,
        incident_id,
        *,
        status="pending",
        outcome=None,
        key=None,
        evidence=None,
        result=None,
        calls=0,
        err=None,
        slug="air_quality",
    ):
        with self.engine.begin() as c:
            return c.execute(
                text(INV),
                {
                    "i": incident_id,
                    "p": self.ids[slug],
                    "status": status,
                    "outcome": outcome,
                    "key": key or str(uuid.uuid4()),
                    "evidence": json.dumps(evidence if evidence is not None else []),
                    "result": json.dumps(result) if result is not None else None,
                    "calls": calls,
                    "err": err,
                },
            ).scalar_one()


@pytest.fixture
def ip(clean_db):
    engine = create_engine(clean_db, pool_size=20, max_overflow=20)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as s, s.begin():
        registry_cli.run(s, "seed", {}, out=lambda *_: None)
    with engine.connect() as probe:  # closed explicitly: a leaked txn blocks the next TRUNCATE
        ids = {r[0]: r[1] for r in probe.execute(text("select slug, id from pipeline"))}
    with engine.begin() as c:
        c.execute(
            text(
                "insert into operator_account (id, email, password_hash, role) "
                "values (:a, 'a@example.test', 'x', 'operator')"
            ),
            {"a": OPERATOR},
        )
        c.execute(text("insert into llm_setting (id) values (1)"))  # TRUNCATE removed the seed
    obj = IP(clean_db, engine, factory, ids)
    yield obj
    engine.dispose()
