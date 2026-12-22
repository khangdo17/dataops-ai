# ruff: noqa: E501, S608
"""Migrations 0004/0005 + DB-enforced incident invariants, via raw SQL (contract section 3/8)."""

from __future__ import annotations

import uuid

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from dataops_ai.data_plane.migration_runner import alembic_config
from dataops_ai.data_plane.models import Base

OP = "00000000-0000-0000-0000-0000000000aa"
HUMAN = f"human:{OP}"

PIPE = (
    "insert into pipeline (slug, display_name, repo_url, supabase_project_ref, run_metadata_table,"
    " declared_schedule, declared_schedule_interval_seconds, job_timeout_seconds,"
    " has_run_id_correlator, freshness_threshold_seconds, is_simulated) values "
    "(:slug, 'x', 'r', 'p', 't', 'cron', 60, 60, false, 100, false) returning id"
)
INC = (
    "insert into incident (pipeline_id, is_simulated, type, dedup_key, severity, status,"
    " lifecycle_state, detected_at, summary, evidence) values "
    "(:p, false, :type, :key, 'critical', 'open', 'detected', now(), 's', '{}')"
    " returning id"
)
EV = (
    "insert into incident_event (incident_id, is_simulated, actor, event_type, to_state)"
    " values (:i, false, 'system', 'detected', 'detected')"
)


@pytest.fixture
def db(clean_db):
    engine = create_engine(clean_db)
    with engine.begin() as c:
        # clean_db TRUNCATEs every table, including the migration-seeded config rows
        c.execute(
            text(
                "insert into detection_rule_config (rule_type, severity, auto_resolve_on_clear) "
                "values ('run_failed','critical',false), ('run_stuck','critical',true)"
            )
        )
        pid = c.execute(text(PIPE), {"slug": "p1"}).scalar_one()
        c.execute(
            text(
                "insert into operator_account (id, email, password_hash, role) "
                "values (:i, 'o@example.test', 'x', 'operator')"
            ),
            {"i": OP},
        )
    yield engine, pid
    engine.dispose()


def make_incident(engine, pid, *, type_="run_failed", key=None):
    """Incident + its detected event in one transaction (what the trigger demands)."""
    with engine.begin() as c:
        iid = c.execute(
            text(INC), {"p": pid, "type": type_, "key": key or str(uuid.uuid4())}
        ).scalar_one()
        c.execute(text(EV), {"i": iid})
    return iid


def test_migration_0004_0005_up_down_up_and_models_match(schema_factory):
    url = schema_factory()
    cfg = alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(cfg, "0003")
        command.upgrade(cfg, "head")
        with engine.connect() as c:
            from alembic.autogenerate import compare_metadata
            from alembic.migration import MigrationContext

            diff = compare_metadata(MigrationContext.configure(c), Base.metadata)
        assert diff == []
        command.downgrade(cfg, "0003")
        with engine.connect() as c:
            assert not c.execute(text("select to_regclass('incident')")).scalar()
            assert not c.execute(
                text(
                    "select 1 from pg_proc where proname='incident_guard' and pronamespace = current_schema()::regnamespace"
                )
            ).all()
        command.upgrade(cfg, "head")
        with engine.connect() as c:
            assert c.execute(text("select count(*) from detection_rule_config")).scalar() == 6
            assert c.execute(text("select count(*) from detection_setting")).scalar() == 1
    finally:
        engine.dispose()


def test_seeded_defaults(schema_factory):
    url = schema_factory()
    command.upgrade(alembic_config(url), "head")
    engine = create_engine(url)
    with engine.connect() as c:
        rows = dict(
            (r[0], (r[1], r[2], r[3]))
            for r in c.execute(
                text(
                    "select rule_type, severity, enabled, auto_resolve_on_clear from detection_rule_config"
                )
            )
        )
    engine.dispose()
    assert rows["run_partial_streak"] == ("warning", True, False)
    assert rows["run_stuck"] == ("critical", True, True)
    assert all(v[0] == "critical" for k, v in rows.items() if k != "run_partial_streak")
    assert [k for k, v in rows.items() if v[2]] == ["run_stuck"]


def test_auto_resolve_check_rejects_other_types(db):
    engine, _ = db
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(
            text(
                "update detection_rule_config set auto_resolve_on_clear=true where rule_type='run_failed'"
            )
        )


def test_detection_setting_singleton_and_thresholds(db):
    engine, pid = db
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(text("insert into detection_setting (id) values (2)"))
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(text("update pipeline set partial_streak_threshold=1 where id=:p"), {"p": pid})
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(
            text("update pipeline set connector_unavailable_threshold=0 where id=:p"), {"p": pid}
        )
    with engine.begin() as c:
        assert c.execute(text("select connector_unavailable_threshold from pipeline")).scalar() == 3


def test_event_is_append_only(db):
    engine, pid = db
    iid = make_incident(engine, pid)
    for sql in (
        "update incident_event set actor='ai_agent' where incident_id=:i",
        "delete from incident_event where incident_id=:i",
    ):
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as c:
            c.execute(text(sql), {"i": iid})


def test_incident_never_deleted_and_identity_immutable(db):
    engine, pid = db
    iid = make_incident(engine, pid)
    with pytest.raises(DBAPIError, match="never deleted"), engine.begin() as c:
        c.execute(text("delete from incident where id=:i"), {"i": iid})
    for col, val in (
        ("dedup_key", "'other'"),
        ("type", "'run_stuck'"),
        ("detected_at", "now() + interval '1 day'"),
        ("created_at", "now() + interval '1 day'"),
    ):
        with pytest.raises(DBAPIError, match="immutable"), engine.begin() as c:
            c.execute(text(f"update incident set {col}={val} where id=:i"), {"i": iid})
    with pytest.raises(DBAPIError), engine.begin() as c:  # pipeline_id / is_simulated pinned
        c.execute(text("update incident set is_simulated=true where id=:i"), {"i": iid})


def test_insert_without_event_fails_at_commit(db):
    engine, pid = db
    with pytest.raises(DBAPIError, match="without an incident_event"), engine.begin() as c:
        c.execute(text(INC), {"p": pid, "type": "run_failed", "key": "k"})
    with engine.begin() as c:
        assert c.execute(text("select count(*) from incident")).scalar() == 0


def test_state_change_without_event_fails_at_commit_and_with_event_succeeds(db):
    engine, pid = db
    iid = make_incident(engine, pid)
    resolve = (
        "update incident set lifecycle_state='resolved', status='resolved', resolved_at=now() "
        "where id=:i"
    )
    with pytest.raises(DBAPIError, match="without an incident_event"), engine.begin() as c:
        c.execute(text(resolve), {"i": iid})
    with engine.begin() as c:
        assert (
            c.execute(text("select lifecycle_state from incident where id=:i"), {"i": iid}).scalar()
            == "detected"
        )
        c.execute(text(resolve), {"i": iid})
        c.execute(
            text(
                "insert into incident_event (incident_id, is_simulated, actor, event_type,"
                " from_state, to_state) values (:i, false, :a, 'resolved', 'detected', 'resolved')"
            ),
            {"i": iid, "a": HUMAN},
        )
    # an event from an EARLIER transaction does not satisfy a later state change
    reopen = (
        "update incident set lifecycle_state='reopened', status='open', resolved_at=null "
        "where id=:i"
    )
    with pytest.raises(DBAPIError, match="without an incident_event"), engine.begin() as c:
        c.execute(text(reopen), {"i": iid})
    # non-lifecycle columns (evidence) need no event
    with engine.begin() as c:
        c.execute(
            text("update incident set evidence=cast(:e as jsonb) where id=:i"),
            {"i": iid, "e": '{"a": 1}'},
        )


def test_status_consistency_check(db):
    engine, pid = db
    iid = make_incident(engine, pid)
    bad = [
        "update incident set status='resolved' where id=:i",  # detected but resolved
        "update incident set status='acknowledged' where id=:i",  # no ack
        "update incident set acknowledged_at=now() where id=:i",  # ack without acknowledged_by
        "update incident set lifecycle_state='resolved', status='open' where id=:i",
        "update incident set lifecycle_state='resolved', status='resolved' where id=:i",  # no resolved_at
        "update incident set resolved_at=now() where id=:i",  # resolved_at while open
    ]
    for sql in bad:
        with pytest.raises(IntegrityError), engine.begin() as c:
            c.execute(text(sql), {"i": iid})
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(text(INC), {"p": pid, "type": "run_failed", "key": ""})


def test_actor_and_enum_checks(db):
    engine, pid = db
    iid = make_incident(engine, pid)
    for actor, ev in (("bob", "comment"), ("human:abc", "comment"), ("system", "bogus")):
        with pytest.raises(IntegrityError), engine.begin() as c:
            c.execute(
                text(
                    "insert into incident_event (incident_id, is_simulated, actor, event_type)"
                    " values (:i, false, :a, :e)"
                ),
                {"i": iid, "a": actor, "e": ev},
            )
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(
            text(INC.replace("'critical'", "'high'")), {"p": pid, "type": "run_failed", "key": "z"}
        )


def test_unique_dedup_key_and_one_open_episode_index(db):
    engine, pid = db
    make_incident(engine, pid, key="k1")
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(text(INC), {"p": pid, "type": "run_failed", "key": "k1"})
    # episode type: second open uncleared row rejected; run types allow many
    make_incident(engine, pid, type_="freshness_sla_breach", key="f1")
    with pytest.raises(IntegrityError, match="ux_incident_one_open_episode"):
        make_incident(engine, pid, type_="freshness_sla_breach", key="f2")
    make_incident(engine, pid, type_="run_failed", key="k2")
    make_incident(engine, pid, type_="schema_drift", key="d1")
    make_incident(engine, pid, type_="schema_drift", key="d2")
    # clearing the condition frees the slot
    with engine.begin() as c:
        c.execute(text("update incident set condition_cleared_at=now() where dedup_key='f1'"))
        c.execute(
            text(
                "insert into incident_event (incident_id, is_simulated, actor, event_type)"
                " select id, is_simulated, 'system', 'condition_cleared' from incident"
                " where dedup_key='f1'"
            )
        )
    make_incident(engine, pid, type_="freshness_sla_breach", key="f2")


def test_simulated_pin_composite_fk(db):
    engine, pid = db
    iid = make_incident(engine, pid)
    with pytest.raises(IntegrityError), engine.begin() as c:  # event claims simulated
        c.execute(
            text(
                "insert into incident_event (incident_id, is_simulated, actor, event_type)"
                " values (:i, true, 'system', 'comment')"
            ),
            {"i": iid},
        )
    with pytest.raises(IntegrityError), engine.begin() as c:  # incident claims simulated pipeline
        c.execute(
            text(INC.replace("false,", "true,", 1)), {"p": pid, "type": "run_failed", "key": "s"}
        )
