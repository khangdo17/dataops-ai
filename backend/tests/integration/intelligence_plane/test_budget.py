# ruff: noqa: E501, S608, S603
"""Budget ledger, pricing, admission and fail-closed matrix against real PostgreSQL (no network)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import DBAPIError

from dataops_ai.intelligence_plane.budget import ledger
from dataops_ai.intelligence_plane.budget.admission import check_live_gates
from dataops_ai.intelligence_plane.budget.errors import (
    AdmissionRejected,
    BudgetError,
    BudgetExhausted,
    LiveDisabled,
    NoApiKey,
    NoPrice,
)
from dataops_ai.intelligence_plane.providers.protocols import (
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUsage,
)

from .conftest import NOW

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
MODEL = "gpt-6-luna"


def configure(
    ip,
    *,
    daily="1",
    monthly="15",
    eval_="3",
    conc=5,
    per_min=10,
    per_hour=100,
    per_inc=10,
    price=True,
):
    ip.q("delete from llm_setting")
    ip.q(
        "insert into llm_setting (id, daily_budget_usd, monthly_budget_usd, eval_budget_usd, max_concurrent,"
        " max_starts_per_minute, max_starts_per_hour, max_per_incident_per_hour)"
        " values (1, :d, :m, :e, :c, :pm, :ph, :pi)",
        d=daily,
        m=monthly,
        e=eval_,
        c=conc,
        pm=per_min,
        ph=per_hour,
        pi=per_inc,
    )
    if price:
        ip.q(
            "insert into llm_model_price (model, kind, input_per_mtok, cached_input_per_mtok, output_per_mtok, as_of, source_url)"
            " values (:m, 'chat', 0.10, 0.01, 0.50, '2026-12-22', 'u') on conflict (model) do nothing",
            m=MODEL,
        )
        ip.q(
            "insert into llm_model_price (model, kind, input_per_mtok, as_of, source_url)"
            " values ('text-embedding-3-small', 'embedding', 0.02, '2026-12-22', 'u') on conflict (model) do nothing"
        )


def reserve(
    ip,
    *,
    purpose="investigation",
    est_in=10_000,
    max_out=10_000,
    inv=None,
    now=NOW,
    provider="openai",
    model=MODEL,
    kind="chat",
):
    with ip.factory() as s:
        r = ledger.reserve(s, purpose, model, kind, est_in, max_out, inv, now, provider=provider)
        s.commit()
        return r


def running_investigation(ip, inc=None, started=NOW):
    inc = inc or ip.incident()
    iid = ip.investigation_raw(inc, status="running")
    ip.q("update investigation set started_at=:s where id=:i", s=started, i=iid)
    return iid, inc


# worst case for est_in=10k, max_out=10k at 0.10/0.50 per Mtok = (1000 + 5000)/1e6 = 0.006
WORST = Decimal("0.006000")


def test_reserve_records_worst_case_and_snapshot(ip):
    configure(ip)
    r = reserve(ip)
    assert r.reserved_usd == WORST
    row = ip.q(
        "select status, reserved_usd, price_snapshot->>'input_per_mtok', provider from llm_usage"
    )[0]
    assert (
        row[0] == "reserved"
        and row[1] == WORST
        and Decimal(row[2]) == Decimal("0.10")
        and row[3] == "openai"
    )


def test_settle_uses_actual_usage_and_snapshot_price_and_flags_overrun(ip):
    configure(ip)
    r = reserve(ip)
    ip.q(
        "update llm_model_price set input_per_mtok=99"
    )  # a later price change must not alter settlement
    with ip.factory() as s:
        row = ledger.settle(
            s, r.usage_id, ProviderUsage(1200, 200, 900, 700), now=NOW, latency_ms=1234
        )
        s.commit()
    assert row.status == "settled" and row.actual_usd == Decimal("0.000552") and not row.overrun
    assert (row.input_tokens, row.cached_input_tokens, row.output_tokens, row.reasoning_tokens) == (
        1200,
        200,
        900,
        700,
    )
    r2 = reserve(ip)
    with ip.factory() as s:
        row = ledger.settle(s, r2.usage_id, ProviderUsage(100_000, 0, 100_000, 0), now=NOW)
        s.commit()
    assert row.overrun  # actual > reserved is recorded, not hidden
    with ip.factory() as s, pytest.raises(BudgetError, match="settled"):
        ledger.settle(s, r.usage_id, ProviderUsage(), now=NOW)


def test_offline_rows_cost_zero_bypass_price_and_budget_but_pass_admission(ip):
    # no setting row at all, no price rows
    ip.q("delete from llm_setting")
    iid, _ = running_investigation(ip)
    r = reserve(ip, inv=iid, provider="offline", model="offline-rules-v1")
    assert r.reserved_usd == 0
    with ip.factory() as s:
        row = ledger.settle(s, r.usage_id, ProviderUsage(), now=NOW)
        s.commit()
    assert row.actual_usd == 0 and row.provider == "offline"


def test_offline_admission_still_enforced_when_limits_are_set(ip):
    configure(ip, conc=1)
    a, _ = running_investigation(ip)
    b, _ = running_investigation(ip)
    with pytest.raises(AdmissionRejected):
        reserve(ip, inv=b, provider="offline", model="offline-rules-v1")
    ip.q("update investigation set status='failed', error_code='X' where id=:i", i=a)
    reserve(ip, inv=b, provider="offline", model="offline-rules-v1")


@pytest.mark.parametrize(
    "setup,exc",
    [
        (lambda ip: ip.q("delete from llm_model_price"), NoPrice),
        (lambda ip: ip.q("update llm_model_price set input_per_mtok=0"), NoPrice),
        (
            lambda ip: ip.q("update llm_model_price set output_per_mtok=0 where kind='chat'"),
            NoPrice,
        ),
        (lambda ip: ip.q("delete from llm_setting"), BudgetExhausted),
        (lambda ip: ip.q("update llm_setting set daily_budget_usd=0"), BudgetExhausted),
        (lambda ip: ip.q("update llm_setting set monthly_budget_usd=0"), BudgetExhausted),
    ],
)
def test_fail_closed_matrix_for_live_reservations(ip, setup, exc):
    configure(ip)
    setup(ip)
    iid, _ = running_investigation(ip)
    with pytest.raises(exc):
        reserve(ip, inv=iid)
    assert ip.scalar("select count(*) from llm_usage") == 0  # nothing was reserved


def test_live_admission_limits_default_zero_refuse(ip):
    configure(ip, conc=0)
    iid, _ = running_investigation(ip)
    with pytest.raises(AdmissionRejected):
        reserve(ip, inv=iid)


def test_live_gate_codes():
    class S:
        llm_provider, llm_live_enabled = "offline", False

    with pytest.raises(LiveDisabled):
        check_live_gates(S, key_present=True)
    S.llm_provider = "openai"
    with pytest.raises(LiveDisabled):
        check_live_gates(S, key_present=True)
    S.llm_live_enabled = True
    with pytest.raises(NoApiKey):
        check_live_gates(S, key_present=False)
    check_live_gates(S, key_present=True)


def test_daily_cap_blocks_and_rolls_over_with_injected_clock(ip):
    configure(ip, daily="0.012", monthly="15")
    reserve(ip)
    reserve(ip)
    with pytest.raises(BudgetExhausted, match="daily"):
        reserve(ip)
    reserve(ip, now=NOW + timedelta(days=1))  # next UTC day: new window


def test_monthly_cap_and_month_rollover(ip):
    configure(ip, daily="1", monthly="0.012")
    day1 = datetime(2026, 12, 3, 9, tzinfo=UTC)
    reserve(ip, now=day1)
    reserve(ip, now=day1 + timedelta(days=1))
    with pytest.raises(BudgetExhausted, match="monthly"):
        reserve(ip, now=day1 + timedelta(days=2))
    reserve(ip, now=datetime(2027, 1, 1, 0, 0, tzinfo=UTC))  # new month


def test_eval_cap_is_inside_the_daily_cap(ip):
    configure(ip, daily="1", monthly="15", eval_="0.012")
    reserve(ip, purpose="eval")
    reserve(ip, purpose="eval")
    with pytest.raises(BudgetExhausted, match="eval"):
        reserve(ip, purpose="eval")
    reserve(ip, purpose="investigation")  # other purposes unaffected by the eval cap
    configure(ip, daily="0.012", monthly="15", eval_="3")
    ip.q("truncate llm_usage cascade")
    reserve(ip, purpose="eval")
    reserve(ip, purpose="eval")
    with pytest.raises(BudgetExhausted, match="daily"):
        reserve(ip, purpose="eval")  # eval budget 3 USD cannot exceed the 0.012 daily cap
    configure(ip, eval_="0")
    ip.q("truncate llm_usage cascade")
    with pytest.raises(BudgetExhausted, match="eval"):
        reserve(ip, purpose="eval")


def test_uncertain_stays_charged_release_frees_reconcile_audits(ip):
    configure(ip, daily="0.012")
    a, b = reserve(ip), reserve(ip)
    with pytest.raises(BudgetExhausted):
        reserve(ip)
    with ip.factory() as s:
        ledger.mark_uncertain(s, a.usage_id, now=NOW, error_code="PROVIDER_TIMEOUT")
        ledger.release(s, b.usage_id, now=NOW, error_code="PROVIDER_RATE_LIMITED")
        s.commit()
    with pytest.raises(
        BudgetExhausted
    ):  # uncertain (0.006) + new (0.006)... one slot freed by release only
        reserve(ip), reserve(ip)
    assert (
        ip.scalar("select coalesce(sum(reserved_usd),0) from llm_usage where status='uncertain'")
        == WORST
    )
    with ip.factory() as s:  # reconcile: the only way out, audited
        row = ledger.reconcile(s, a.usage_id, Decimal("0.001"), now=NOW, actor="human:op")
        s.commit()
    assert (
        row.status == "settled"
        and row.actual_usd == Decimal("0.001")
        and row.outcome == "reconciled_by:human:op"
    )
    with ip.factory() as s, pytest.raises(BudgetError, match="only uncertain"):
        ledger.reconcile(s, a.usage_id, Decimal(0), now=NOW, actor="x")
    with pytest.raises(DBAPIError):  # settled amount is final at the DB level too
        ip.q("update llm_usage set actual_usd=0.5 where id=:i", i=a.usage_id)


def test_crash_between_reserve_and_settle_leaves_an_uncertain_charge(ip):
    configure(ip)
    iid, _ = running_investigation(ip)
    r = reserve(ip, inv=iid)
    with ip.factory() as s:  # the worker died; reconciliation orphans the run
        assert ledger.orphan_investigation_usage(s, iid, now=NOW) == 1
        s.commit()
    st, amount = ip.q("select status, reserved_usd from llm_usage where id=:i", i=r.usage_id)[0]
    assert st == "uncertain" and amount == WORST


def test_interrupted_request_accounting_by_error_type(ip):
    assert ledger.classify_provider_error(ProviderTimeout("t")) == "uncertain"
    assert ledger.classify_provider_error(ProviderRateLimited("r")) == "release"
    from dataops_ai.intelligence_plane.providers.protocols import ProviderBadResponse

    assert (
        ledger.classify_provider_error(ProviderBadResponse("x", usage=ProviderUsage(1, 0, 1, 0)))
        == "settle"
    )


def _finished(ip, inc, started):
    iid = ip.investigation_raw(inc, status="failed", err="X")
    ip.q("update investigation set started_at=:s where id=:i", s=started, i=iid)
    return iid


def test_admission_concurrent_limit(ip):
    configure(ip, conc=2)
    running_investigation(ip)
    me, _ = running_investigation(ip)  # 1 other + me = 2: ok
    reserve(ip, inv=me)
    running_investigation(ip)  # now 2 others + me = 3 > 2
    with pytest.raises(AdmissionRejected, match="concurrent"):
        reserve(ip, inv=me)


def test_admission_per_minute_and_per_hour_starts(ip):
    configure(ip, per_min=2, per_hour=3)
    inc = ip.incident()
    _finished(ip, inc, NOW - timedelta(seconds=30))
    me, _ = running_investigation(ip)  # 1 other started in the last minute + me = 2: ok
    reserve(ip, inv=me)
    _finished(ip, ip.incident(), NOW - timedelta(seconds=10))
    with pytest.raises(AdmissionRejected, match="per-minute"):
        reserve(ip, inv=me)
    ip.q(
        "update investigation set started_at=:s where id <> :m", s=NOW - timedelta(minutes=30), m=me
    )
    reserve(ip, inv=me)  # minute window clear; 2 others + me = 3 <= 3 per hour
    _finished(ip, ip.incident(), NOW - timedelta(minutes=20))
    with pytest.raises(AdmissionRejected, match="per-hour"):
        reserve(ip, inv=me)
    ip.q("update investigation set started_at=:s where id <> :m", s=NOW - timedelta(hours=2), m=me)
    reserve(ip, inv=me)  # old starts fall out of the window


def test_admission_per_incident_per_hour(ip):
    configure(ip, per_inc=2)
    inc = ip.incident()
    _finished(ip, inc, NOW - timedelta(minutes=40))
    me, _ = running_investigation(ip, inc)
    reserve(ip, inv=me)  # 1 prior + me = 2: ok
    _finished(ip, inc, NOW - timedelta(minutes=10))
    with pytest.raises(AdmissionRejected, match="per-incident"):
        reserve(ip, inv=me)
    other, _ = running_investigation(ip)  # another incident is unaffected
    reserve(ip, inv=other)


# ----------------------------------------------------------------------- concurrency
def test_concurrent_threads_never_exceed_the_budget(ip):
    configure(ip, daily="0.05", monthly="15")  # room for exactly 8 reservations of 0.006
    results: list[str] = []
    barrier = threading.Barrier(24)

    def work():
        with ip.factory() as s:
            barrier.wait()
            try:
                ledger.reserve(s, "investigation", MODEL, "chat", 10_000, 10_000, None, NOW)
                s.commit()
                results.append("ok")
            except BudgetExhausted:
                s.rollback()
                results.append("refused")

    ts = [threading.Thread(target=work) for _ in range(24)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("ok") == 8 and results.count("refused") == 16
    assert ip.scalar("select sum(reserved_usd) from llm_usage") == 8 * WORST <= Decimal("0.05")


WORKER = """
import os, sys
from datetime import datetime, UTC
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from dataops_ai.intelligence_plane.budget import ledger
from dataops_ai.intelligence_plane.budget.errors import BudgetExhausted
f = sessionmaker(create_engine(os.environ["DATABASE_URL"]))
ok = 0
for _ in range(int(sys.argv[1])):
    with f() as s:
        try:
            ledger.reserve(s, "investigation", "gpt-6-luna", "chat", 10_000, 10_000, None,
                           datetime(2026, 12, 22, 12, tzinfo=UTC))
            s.commit(); ok += 1
        except BudgetExhausted:
            s.rollback()
print("OK", ok, flush=True)
"""


def test_concurrent_os_processes_never_exceed_the_budget(ip):
    configure(
        ip, daily="0.05", monthly="15"
    )  # exactly 8 slots; 6 processes x 4 attempts = 24 tries
    env = {**os.environ, "DATABASE_URL": ip.url}
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", WORKER, "4"],
            cwd=BACKEND_DIR,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for _ in range(6)
    ]
    outs = [p.communicate(timeout=120)[0] for p in procs]
    assert all(p.returncode == 0 for p in procs), outs
    won = sum(int(o.split("OK")[-1].strip()) for o in outs)
    assert won == 8
    assert ip.scalar("select count(*) from llm_usage") == 8
    assert ip.scalar("select sum(reserved_usd) from llm_usage") <= Decimal("0.05")
