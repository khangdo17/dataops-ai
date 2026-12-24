# ruff: noqa: E501, S608
"""Migrations 0006/0007 and DB-enforced Phase 4 invariants, via raw SQL (contract section 3)."""

from __future__ import annotations

import json

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from dataops_ai.data_plane.migration_runner import alembic_config
from dataops_ai.data_plane.models import Base

EV2 = [{"id": "E1", "type": "incident"}, {"id": "E2", "type": "triggering_run"}]
GOOD = {"root_cause_hypotheses": [{"statement": "s", "supporting_evidence_ids": ["E1", "E2"]}]}


def test_migrations_up_down_up_and_models_match(schema_factory):
    url = schema_factory()
    cfg = alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(cfg, "0005")
        command.upgrade(cfg, "head")
        with engine.connect() as c:
            from alembic.autogenerate import compare_metadata
            from alembic.migration import MigrationContext

            diff = compare_metadata(MigrationContext.configure(c), Base.metadata)
        assert diff == []
        with engine.connect() as c:
            assert c.execute(text("select count(*) from llm_setting")).scalar() == 1
            row = c.execute(
                text(
                    "select daily_budget_usd, monthly_budget_usd, eval_budget_usd, max_concurrent,"
                    " max_starts_per_minute, max_starts_per_hour, max_per_incident_per_hour from llm_setting"
                )
            ).one()
            assert all(v == 0 for v in row)  # fail-closed defaults
        command.downgrade(cfg, "0005")
        with engine.connect() as c:
            for t in (
                "investigation",
                "llm_usage",
                "llm_setting",
                "llm_model_price",
                "knowledge_base_chunk",
                "knowledge_base_document",
                "incident_resolution_summary",
            ):
                assert not c.execute(text("select to_regclass(:t)"), {"t": t}).scalar(), t
            # Phase 3 intact
            assert c.execute(text("select count(*) from detection_rule_config")).scalar() == 6
            assert c.execute(text("select to_regclass('incident_event')")).scalar()
            assert not c.execute(
                text(
                    "select 1 from pg_proc where proname in ('investigation_citation_guard','llm_usage_guard')"
                    " and pronamespace = current_schema()::regnamespace"
                )
            ).all()
        command.upgrade(cfg, "head")
        with engine.connect() as c:
            assert c.execute(text("select count(*) from llm_setting")).scalar() == 1
    finally:
        engine.dispose()


def test_trigger_must_be_manual(ip):
    inc = ip.incident()
    with pytest.raises(IntegrityError):
        ip.q(
            "insert into investigation (incident_id, pipeline_id, is_simulated, trigger, provider, model,"
            " prompt_version, schema_version, corpus_version, evidence_snapshot_hash, cache_key)"
            " values (:i, :p, false, 'auto', 'offline', 'm', 'p', 's', 'c', 'h', 'k1')",
            i=inc,
            p=ip.ids["air_quality"],
        )


def test_simulated_pin_composite_fk(ip):
    inc = ip.incident()
    with pytest.raises(IntegrityError):
        ip.q(
            "insert into investigation (incident_id, pipeline_id, is_simulated, provider, model,"
            " prompt_version, schema_version, corpus_version, evidence_snapshot_hash, cache_key)"
            " values (:i, :p, true, 'offline', 'm', 'p', 's', 'c', 'h', 'k2')",
            i=inc,
            p=ip.ids["air_quality"],
        )


def test_status_outcome_and_failed_checks(ip):
    inc = ip.incident()
    with pytest.raises(IntegrityError):  # completed needs an outcome
        ip.investigation_raw(inc, status="completed")
    with pytest.raises(IntegrityError):  # outcome only when completed
        ip.investigation_raw(inc, status="pending", outcome="insufficient_evidence")
    with pytest.raises(IntegrityError):  # failed needs error_code
        ip.investigation_raw(inc, status="failed")
    with pytest.raises(IntegrityError):  # unknown status
        ip.investigation_raw(inc, status="weird")
    ip.investigation_raw(inc, status="failed", err="PROVIDER_TIMEOUT")


def test_one_active_investigation_per_incident(ip):
    inc, other = ip.incident(), ip.incident()
    ip.investigation_raw(inc, status="pending")
    with pytest.raises(IntegrityError, match="ux_investigation_one_active_per_incident"):
        ip.investigation_raw(inc, status="running")
    ip.investigation_raw(other, status="running")  # another incident is independent
    ip.q("update investigation set status='failed', error_code='X' where incident_id=:i", i=inc)
    ip.investigation_raw(inc, status="pending")  # a finished row frees the slot


def test_one_completed_per_cache_key(ip):
    inc = ip.incident()
    ip.investigation_raw(inc, status="completed", outcome="insufficient_evidence", key="K")
    with pytest.raises(IntegrityError, match="ux_investigation_one_completed_per_cache_key"):
        ip.investigation_raw(inc, status="completed", outcome="insufficient_evidence", key="K")
    ip.investigation_raw(
        inc, status="failed", err="E", key="K"
    )  # non-completed rows may repeat the key
    ip.investigation_raw(inc, status="failed", err="E", key="K")


@pytest.mark.parametrize(
    "result,evidence",
    [
        (None, EV2),
        ({"root_cause_hypotheses": []}, EV2),
        ({"root_cause_hypotheses": [{"statement": "s", "supporting_evidence_ids": []}]}, EV2),
        ({"root_cause_hypotheses": [{"statement": "s"}]}, EV2),
        ({"root_cause_hypotheses": [{"statement": "s", "supporting_evidence_ids": ["E9"]}]}, EV2),
        (
            {
                "root_cause_hypotheses": [
                    {"statement": "ok", "supporting_evidence_ids": ["E1"]},
                    {"statement": "bad", "supporting_evidence_ids": ["E1", "E7"]},
                ]
            },
            EV2,
        ),
        ({"root_cause_hypotheses": [{"statement": "s", "supporting_evidence_ids": [""]}]}, EV2),
        (GOOD, []),
    ],
)
def test_citation_guard_rejects_unsupported_hypotheses(ip, result, evidence):
    inc = ip.incident()
    with pytest.raises((IntegrityError, DBAPIError)) as ei:
        ip.investigation_raw(
            inc, status="completed", outcome="hypotheses", evidence=evidence, result=result
        )
    assert "hypothes" in str(ei.value).lower() or "evidence" in str(ei.value).lower()


def test_citation_guard_accepts_valid_and_guards_updates(ip):
    inc = ip.incident()
    iid = ip.investigation_raw(inc, status="running", evidence=EV2)
    ip.q(
        "update investigation set status='completed', outcome='hypotheses', result=cast(:r as jsonb) where id=:i",
        r=json.dumps(GOOD),
        i=iid,
    )
    bad = {"root_cause_hypotheses": [{"statement": "s", "supporting_evidence_ids": ["E1", "E5"]}]}
    with pytest.raises(IntegrityError):  # an UPDATE cannot smuggle in an uncited claim either
        ip.q(
            "update investigation set result=cast(:r as jsonb) where id=:i",
            r=json.dumps(bad),
            i=iid,
        )
    with pytest.raises(IntegrityError):  # nor remove the evidence it cites
        ip.q("update investigation set evidence='[]'::jsonb where id=:i", i=iid)


def test_insufficient_evidence_has_no_hypotheses_and_no_provider_call(ip):
    inc = ip.incident()
    with pytest.raises(IntegrityError):
        ip.investigation_raw(inc, status="completed", outcome="insufficient_evidence", calls=1)
    with pytest.raises(IntegrityError):
        ip.investigation_raw(
            inc, status="completed", outcome="insufficient_evidence", result=GOOD, evidence=EV2
        )
    ip.investigation_raw(
        inc,
        status="completed",
        outcome="insufficient_evidence",
        result={"root_cause_hypotheses": []},
    )


def _usage(ip, status="reserved", reserved="0.5", actual=None, **kw):
    with ip.engine.begin() as c:
        return c.execute(
            text(
                "insert into llm_usage (purpose, kind, provider, model, status, reserved_usd, actual_usd)"
                " values ('investigation','chat','openai','gpt-6-luna', :s, :r, :a) returning id"
            ),
            {"s": status, "r": reserved, "a": actual},
        ).scalar_one()


def test_llm_usage_checks_and_no_delete(ip):
    with pytest.raises(IntegrityError):  # settled needs actual
        _usage(ip, status="settled")
    with pytest.raises(IntegrityError):  # money >= 0
        _usage(ip, reserved="-1")
    uid = _usage(ip)
    with pytest.raises(DBAPIError, match="never deleted"):
        ip.q("delete from llm_usage where id=:i", i=uid)
    with pytest.raises(IntegrityError):
        ip.q(
            "insert into llm_usage (purpose, kind, provider, model) values ('bogus','chat','offline','m')"
        )


def test_llm_usage_status_moves_forward_only(ip):
    uid = _usage(ip)
    ip.q("update llm_usage set status='uncertain' where id=:i", i=uid)
    ip.q(
        "update llm_usage set status='settled', actual_usd=0.1 where id=:i", i=uid
    )  # reconcile path
    for bad in ("reserved", "uncertain", "released"):
        with pytest.raises(DBAPIError):
            ip.q("update llm_usage set status=:s where id=:i", s=bad, i=uid)
    with pytest.raises(DBAPIError, match="final"):  # a settled row's amount is final
        ip.q("update llm_usage set actual_usd=0.2 where id=:i", i=uid)
    with pytest.raises(DBAPIError, match="immutable"):
        ip.q("update llm_usage set reserved_usd=9 where id=:i", i=uid)
    rel = _usage(ip)
    ip.q("update llm_usage set status='released' where id=:i", i=rel)
    with pytest.raises(DBAPIError):
        ip.q("update llm_usage set status='settled', actual_usd=0 where id=:i", i=rel)


def test_llm_setting_singleton_and_nonnegative(ip):
    with pytest.raises(IntegrityError):
        ip.q("insert into llm_setting (id) values (2)")
    with pytest.raises(IntegrityError):
        ip.q("update llm_setting set daily_budget_usd=-1")
    with pytest.raises(IntegrityError):
        ip.q("update llm_setting set max_concurrent=-1")


def test_origin_real_iff_incident(ip):
    inc = ip.incident()
    cols = (
        "(origin, incident_id, pipeline_slug, incident_type, symptom_summary, root_cause_summary,"
        " resolution_summary, content_hash)"
    )
    with pytest.raises(IntegrityError):  # real without an incident
        ip.q(
            f"insert into incident_resolution_summary {cols} values ('real', null, 'air_quality','run_failed','a','b','c','h1')"
        )
    with pytest.raises(IntegrityError):  # synthetic must not link an incident
        ip.q(
            f"insert into incident_resolution_summary {cols} values ('synthetic', :i, 'air_quality','run_failed','a','b','c','h2')",
            i=inc,
        )
    ip.q(
        f"insert into incident_resolution_summary {cols} values ('real', :i, 'air_quality','run_failed','a','b','c','h3')",
        i=inc,
    )
    with pytest.raises(IntegrityError):  # one summary per incident
        ip.q(
            f"insert into incident_resolution_summary {cols} values ('real', :i, 'air_quality','run_failed','a','b','c','h4')",
            i=inc,
        )
    ip.q(
        f"insert into incident_resolution_summary {cols} values ('synthetic', null, 'air_quality','run_failed','a','b','c','h5')"
    )
    with pytest.raises(IntegrityError):  # unique (origin, content_hash)
        ip.q(
            f"insert into incident_resolution_summary {cols} values ('synthetic', null, 'air_quality','run_failed','x','y','z','h5')"
        )
    ip.q(
        f"insert into incident_resolution_summary {cols} values ('real', :i2, 'air_quality','run_failed','a','b','c','h5')",
        i2=ip.incident(),
    )


def test_kb_constraints_and_generated_tsv(ip):
    doc = ip.scalar(
        "insert into knowledge_base_document (corpus, source_type, source_path, title, content_hash, last_refreshed_at)"
        " values ('technical_docs','runbook','knowledge/x.md','X','h', now()) returning id"
    )
    with pytest.raises(IntegrityError):
        ip.q(
            "insert into knowledge_base_document (corpus, source_type, source_path, title, content_hash, last_refreshed_at) values ('bogus','r','p','t','h',now())"
        )
    with pytest.raises(IntegrityError):  # unique (corpus, source_path)
        ip.q(
            "insert into knowledge_base_document (corpus, source_type, source_path, title, content_hash, last_refreshed_at) values ('technical_docs','r','knowledge/x.md','t','h',now())"
        )
    ip.q(
        "insert into knowledge_base_chunk (document_id, chunk_index, heading_breadcrumb, chunk_text, chunk_hash, token_count)"
        " values (:d, 0, 'Runbook > Timeouts', 'connection timeout against the upstream', 'c0', 5)",
        d=doc,
    )
    with pytest.raises(IntegrityError):  # unique (document_id, chunk_index)
        ip.q(
            "insert into knowledge_base_chunk (document_id, chunk_index, heading_breadcrumb, chunk_text, chunk_hash, token_count) values (:d, 0, 'a','b','c',1)",
            d=doc,
        )
    with pytest.raises(IntegrityError):  # model set without embedding
        ip.q(
            "insert into knowledge_base_chunk (document_id, chunk_index, heading_breadcrumb, chunk_text, chunk_hash, token_count, embedding_model, embedding_dimensions) values (:d, 1, 'a','b','c',1,'m',1536)",
            d=doc,
        )
    assert (
        ip.scalar(
            "select count(*) from knowledge_base_chunk where tsv @@ plainto_tsquery('english','timeout')"
        )
        == 1
    )
    ip.q("delete from knowledge_base_document where id=:d", d=doc)  # chunks cascade
    assert ip.scalar("select count(*) from knowledge_base_chunk") == 0


def test_degraded_results_are_not_cached_and_can_be_retried(ip):
    inc = ip.incident()
    ip.investigation_raw(inc, status="completed", outcome="degraded", key="D")
    ip.investigation_raw(inc, status="completed", outcome="degraded", key="D")  # repeats allowed
    ip.investigation_raw(
        inc, status="completed", outcome="insufficient_evidence", key="D"
    )  # the cacheable one
    with pytest.raises(IntegrityError, match="ux_investigation_one_completed_per_cache_key"):
        ip.investigation_raw(inc, status="completed", outcome="insufficient_evidence", key="D")
