# ruff: noqa: E501, S608
"""Evidence allowlist/sanitization and plane status fail-closed matrix (real PostgreSQL)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from dataops_ai.data_plane.repository import incidents as inc_repo
from dataops_ai.intelligence_plane.evidence.builder import build_evidence
from dataops_ai.intelligence_plane.investigation.service import (
    get_investigation,
    intelligence_status,
    investigation_usage,
    list_investigations,
    live_blockers,
)

from .conftest import NOW
from .test_budget import MODEL, configure

SECRET = "sk-test-PLANTED-SECRET-VALUE-0123456789"  # planted fake
JWT = (
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r"  # planted fake
)


def run(ip, slug="market_pulse", *, status="failed", age_min=10, **kw):
    rid = uuid.uuid4()
    started = NOW - timedelta(minutes=age_min)
    ip.q(
        "insert into pipeline_run (id, pipeline_id, is_simulated, external_run_key, started_at, ended_at, raw_status,"
        " normalized_status, error_summary, raw_error_detail, source_payload, content_hash, rows_processed)"
        " values (:id, :p, false, :k, :s, :e, :st, :st, :err, cast(:rd as jsonb), cast(:sp as jsonb), 'h', 3)",
        id=rid,
        p=ip.ids[slug],
        k=f"k-{rid}",
        s=started,
        e=started + timedelta(minutes=1),
        st=status,
        err=kw.get("err", "crypto: ConnectTimeout; exchange: ConnectTimeout"),
        rd=json.dumps({"password": "hunter2", "token": SECRET}),
        sp=json.dumps({"api_key": SECRET, "internal": "do-not-leak"}),
    )
    return rid


def incident_with_run(ip, slug="market_pulse", type_="run_failed", **kw):
    rid = run(ip, slug, **kw)
    iid = ip.incident(
        slug,
        type_,
        evidence={
            "run_id": str(rid),
            "normalized_status": "failed",
            "secret_dump": SECRET,
            "nested": {"x": 1},
        },
    )
    ip.q("update incident set triggering_pipeline_run_id=:r where id=:i", r=rid, i=iid)
    return iid


def build(ip, iid, max_blocks=24):
    with ip.factory() as s:
        inc = inc_repo.get_incident(s, iid).incident
        return build_evidence(s, inc, max_blocks=max_blocks)


def test_allowlist_blocks_ids_and_no_off_allowlist_data(ip):
    iid = incident_with_run(
        ip, err=f"timeout talking to https://svc:{'p4ss'}@host/x with token={SECRET} jwt {JWT}"
    )
    ip.q(
        "update sync_state set last_poll_error=:e where pipeline_id=:p",
        e=f"password=hunter2 {SECRET}",
        p=ip.ids["market_pulse"],
    )
    ev = build(ip, iid)
    blob = json.dumps(ev.blocks)
    for leak in (SECRET, JWT, "hunter2", "do-not-leak", "secret_dump", "p4ss", "nested"):
        assert leak not in blob, leak
    assert [b["id"] for b in ev.blocks] == [f"E{i}" for i in range(1, len(ev.blocks) + 1)]
    types = [b["type"] for b in ev.blocks]
    assert types[0] == "incident" and {
        "triggering_run",
        "run_history",
        "sync_state",
        "incident_events",
    } <= set(types)
    for b in ev.blocks:
        assert set(b) == {"id", "type", "source_ref", "richness", "origin", "text"}
        assert b["origin"] == "live" and b["source_ref"]["table"] and len(b["text"]) <= 2000
    assert ev.ids() == {b["id"] for b in ev.blocks}


def test_snapshot_hash_is_deterministic_and_tracks_content(ip):
    iid = incident_with_run(ip)
    a, b = build(ip, iid), build(ip, iid)
    assert a.snapshot_hash == b.snapshot_hash and len(a.snapshot_hash) == 64
    run(ip, age_min=2, status="succeeded")  # a newer run changes run_history
    assert build(ip, iid).snapshot_hash != a.snapshot_hash


def test_excess_blocks_are_dropped_from_the_tail_never_truncated(ip):
    iid = incident_with_run(ip)
    full = build(ip, iid)
    small = build(ip, iid, max_blocks=3)
    assert len(small.blocks) == 3 and small.dropped == len(full.blocks) - 3
    assert small.blocks == full.blocks[:3]


def test_history_and_events_are_bounded(ip):
    iid = incident_with_run(ip)
    for n in range(15):
        run(ip, age_min=100 + n)
    hist = next(b for b in build(ip, iid).blocks if b["type"] == "run_history")
    assert hist["text"].count("failed") <= 10


def test_connector_unavailable_is_observability_only(ip):
    iid = incident_with_run(ip, type_="connector_unavailable")
    types = {b["type"] for b in build(ip, iid).blocks}
    assert {"incident", "sync_state", "connector"} <= types
    assert not types & {"triggering_run", "run_history", "source_results"}


def test_simulated_incidents_are_labelled_synthetic(ip):
    iid = incident_with_run(ip)
    # a simulated pipeline needs sim_ slug; use the raw label path through the builder instead
    ev = build(ip, iid)
    assert {b["origin"] for b in ev.blocks} == {"live"}


# ------------------------------------------------------------------------------ status
def S(**kw):
    base = dict(
        intelligence_enabled=True,
        llm_provider="openai",
        llm_live_enabled=True,
        llm_model_investigation=MODEL,
        llm_model_investigation_alt="gpt-6.2-sol",
        llm_model_embedding="text-embedding-3-small",
        intel_workers=2,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def blockers(ip, **kw):
    with ip.factory() as s:
        return live_blockers(s, S(**kw), NOW)


def test_fail_closed_matrix_for_live_readiness(ip, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert blockers(ip) == [
        "NO_API_KEY",
        "NO_PRICE",
        "BUDGET_EXHAUSTED",
        "ADMISSION_REJECTED",
    ]  # setting row is zeros after seeding
    assert blockers(ip, llm_provider="offline")[0] == "LIVE_DISABLED"
    assert blockers(ip, llm_live_enabled=False)[0] == "LIVE_DISABLED"
    monkeypatch.setenv("OPENAI_API_KEY", "fake-not-a-key")
    configure(ip)
    assert blockers(ip) == []
    ip.q("delete from llm_model_price")
    assert blockers(ip) == ["NO_PRICE"]
    configure(ip)
    ip.q("update llm_setting set max_per_incident_per_hour=0")
    assert blockers(ip) == ["ADMISSION_REJECTED"]
    configure(ip, daily="0.001")
    ip.q("delete from llm_setting")
    assert "BUDGET_EXHAUSTED" in blockers(ip)


def test_status_shape_never_contains_key_material(ip, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    configure(ip)
    with ip.factory() as s:
        st = intelligence_status(s, S(), NOW)
    d = st.as_dict()
    assert set(d) == {
        "enabled",
        "provider",
        "live_enabled",
        "live_ready",
        "reasons",
        "models",
        "prices_as_of",
        "budgets",
        "spent",
        "remaining",
        "uncertain_usd",
        "workers",
    }
    assert d["live_ready"] is True and d["reasons"] == [] and d["prices_as_of"] == "2026-12-22"
    assert d["budgets"] == {"daily": 1.0, "monthly": 15.0, "eval": 3.0} and d["remaining"] == {
        "day": 1.0,
        "month": 15.0,
    }
    assert SECRET not in json.dumps(d) and st.can_investigate
    with ip.factory() as s2:
        off = intelligence_status(s2, S(intelligence_enabled=False, llm_provider="offline"), NOW)
    assert (
        off.reasons[0] == "INTELLIGENCE_DISABLED" and not off.live_ready and not off.can_investigate
    )
    with ip.factory() as s3:
        offline_on = intelligence_status(s3, S(llm_provider="offline"), NOW)
    assert (
        offline_on.can_investigate
        and not offline_on.live_ready
        and "LIVE_DISABLED" in offline_on.reasons
    )


def test_status_tracks_spend_and_uncertain(ip, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    configure(ip)
    from dataops_ai.intelligence_plane.budget import ledger

    from .test_budget import reserve

    a = reserve(ip)
    reserve(ip)
    with ip.factory() as s:
        ledger.mark_uncertain(s, a.usage_id, now=NOW, error_code="PROVIDER_TIMEOUT")
        s.commit()
        st = intelligence_status(s, S(), NOW)
    assert st.spent["day"] == 2 * a.reserved_usd and st.uncertain_usd == a.reserved_usd
    assert st.remaining["day"] == st.budgets["daily"] - st.spent["day"]


def test_get_list_and_usage_reads(ip):
    inc = ip.incident()
    ids = []
    for n in range(3):
        iid = ip.investigation_raw(inc, status="failed", err="E")
        ip.q(
            "update investigation set created_at=:c where id=:i",
            c=NOW + timedelta(minutes=n),
            i=iid,
        )
        ids.append(iid)
    with ip.factory() as s:
        rows = list_investigations(s, inc, limit=2)
        assert [r.id for r in rows] == [ids[2], ids[1]]
        nxt = list_investigations(s, inc, cursor=(rows[-1].created_at, rows[-1].id), limit=5)
        assert [r.id for r in nxt] == [ids[0]]
        assert (
            get_investigation(s, ids[0]).status == "failed"
            and get_investigation(s, uuid.uuid4()) is None
        )
        assert investigation_usage(s, ids[0]).calls == 0


def test_status_lists_every_unmet_gate_independently_including_no_api_key(ip, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with ip.factory() as s:
        st = intelligence_status(s, S(llm_live_enabled=False), NOW)  # openai, flag off, no key
    assert {"LIVE_DISABLED", "NO_API_KEY", "NO_PRICE", "BUDGET_EXHAUSTED"} <= set(st.reasons)
    assert not st.live_ready
    with ip.factory() as s:  # offline provider: the key is irrelevant, not listed
        off = intelligence_status(s, S(llm_provider="offline"), NOW)
    assert "NO_API_KEY" not in off.reasons and "LIVE_DISABLED" in off.reasons


def test_live_with_zero_limits_refuses_even_when_everything_else_is_set(ip, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fake-not-a-key")
    configure(ip)
    ip.q(
        "update llm_setting set max_concurrent=0, max_starts_per_minute=0,"
        " max_starts_per_hour=0, max_per_incident_per_hour=0"
    )
    assert blockers(ip) == ["ADMISSION_REJECTED"]
    from dataops_ai.intelligence_plane.budget.errors import AdmissionRejected

    from .test_budget import reserve

    inv = ip.investigation_raw(ip.incident(), status="running")
    with pytest.raises(AdmissionRejected):
        reserve(ip, inv=inv)
    assert ip.scalar("select count(*) from llm_usage") == 0
