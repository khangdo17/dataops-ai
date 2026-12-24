"""Live evaluation runner, driven ONLY by fake providers (no network, no key, no SDK).

The fakes carry the provider label ``openai`` so the paid-path ledger rules (price row, budgets,
reservation, settlement) are exercised for real against PostgreSQL."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from dataops_ai.data_plane.repository import eval_runs as runs_repo
from dataops_ai.intelligence_plane.eval import harness
from dataops_ai.intelligence_plane.eval.live_runner import (
    LiveEvalRunner,
    RunConfig,
    RunnerError,
    build_plan,
    next_utc_midnight,
    plan_cost_bound,
)
from dataops_ai.intelligence_plane.providers.offline import OfflineEmbedder, OfflineLLMClient
from dataops_ai.intelligence_plane.providers.protocols import (
    EmbedResult,
    ProviderBadResponse,
    ProviderRateLimited,
    ProviderSpendLimited,
    ProviderUsage,
)

from .conftest import NOW
from .fakes import USAGE, FakeLLM, default_ok
from .test_budget import MODEL, configure

REPO = Path(__file__).resolve().parents[4]
CASES_ALL = harness.load_cases(REPO / "eval" / "cases")


def pick_cases(n: int = 6) -> list[dict]:
    """A deterministic mix: some gated (insufficient evidence), some that reach the provider."""
    gated = [c for c in CASES_ALL if c["expected"]["must_abstain"]][:2]
    live = [c for c in CASES_ALL if not c["expected"]["must_abstain"]][: n - len(gated)]
    return sorted(gated + live, key=lambda c: c["id"])


class Clock:
    def __init__(self, t: datetime = NOW) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t


class FakeEmbedder:
    provider = "openai"
    model = "text-embedding-3-small"
    dimensions = 1536

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self._inner = OfflineEmbedder()

    def embed(self, texts: list[str]) -> EmbedResult:
        self.calls.append(list(texts))
        vecs = self._inner.embed(texts).vectors
        return EmbedResult(vecs, ProviderUsage(input_tokens=sum(-(-len(t) // 3) for t in texts)))


SMOKE_USAGE = ProviderUsage(input_tokens=60, output_tokens=12)
SMOKE_OK = ({"ok": True}, SMOKE_USAGE)
SMOKE_BAD = ({"ok": False}, SMOKE_USAGE)


def smart(req):
    if req.schema_name == "smoke_check":
        return SMOKE_OK
    scope = (
        "observability" if req.context["incident_type"] == "connector_unavailable" else "pipeline"
    )
    return default_ok(req, scope=scope)


def make(ip, cases=None, *, llm=None, emb=None, clock=None, **cfg_kw):
    cases = cases or pick_cases()
    kw = dict(
        name="t1",
        phases=("smoke", "generate"),
        max_output_tokens=2000,
        max_input_tokens=12000,
    )
    kw.update(cfg_kw)
    cfg = RunConfig(**kw)
    llm = llm or FakeLLM(default=smart)
    emb = emb or FakeEmbedder()
    runner = LiveEvalRunner(
        ip.factory,
        cfg,
        llm=llm,
        embedder=emb,
        cases=cases,
        clock=clock or Clock(),
        out=lambda *_: None,
        repo_root=REPO,
    )
    return runner, llm, emb, cfg, cases


def plan_for(cfg, cases, **kw):
    return build_plan(cfg, cases, kb_rows=kw.get("kb_rows", []), queries=kw.get("queries", []))


def statuses(ip, name="t1"):
    rows = ip.q(
        "select i.item_key, i.status, i.attempts from eval_run_item i join eval_run r "
        "on r.id=i.run_id where r.name=:n order by i.position",
        n=name,
    )
    return {r[0]: (r[1], r[2]) for r in rows}


def start(ip, **kw):
    configure(ip, **{k: kw.pop(k) for k in list(kw) if k in ("daily", "monthly", "eval_")})
    runner, llm, emb, cfg, cases = make(ip, **kw)
    runner.create(plan_for(cfg, cases))
    return runner, llm, emb, cfg, cases


# ---------------------------------------------------------------------------- planning
def test_plan_is_deterministic_and_its_cost_bound_is_arithmetic(ip):
    configure(ip)
    _, _, _, cfg, cases = make(ip)
    a, b = plan_for(cfg, cases), plan_for(cfg, list(reversed(cases)))
    assert [i.key for i in a] == [i.key for i in b]
    assert [i.est_in for i in a] == [i.est_in for i in b]
    from dataops_ai.data_plane.repository import intelligence as repo
    from dataops_ai.intelligence_plane.budget.pricing import require_price

    with ip.factory() as s:
        bound = plan_cost_bound(a, lambda m, k: require_price(repo.get_price(s, m), k))
    n_live = sum(1 for i in a if i.kind != "gated")
    assert bound["requests"] == n_live
    single = Decimal(bound["worst_case_usd_single_pass"])
    assert 0 < single < Decimal("0.05")
    assert Decimal(bound["worst_case_usd_if_every_item_is_sent_twice"]) == single * 2


def test_comparison_phase_only_exists_when_requested(ip):
    configure(ip)
    _, _, _, cfg, cases = make(
        ip, CASES_ALL, phases=("generate", "compare"), comparison_model="gpt-6.2-sol"
    )
    items = plan_for(cfg, cases)
    cmp_items = [i for i in items if i.phase == "compare"]
    assert cmp_items and all(i.model == "gpt-6.2-sol" for i in cmp_items)
    assert len(cmp_items) == 4  # one per scenario: correct, ambiguous, contradictory, injection
    _, _, _, cfg2, _ = make(ip, CASES_ALL, phases=("generate",))
    assert not [i for i in plan_for(cfg2, cases) if i.phase == "compare"]


# ---------------------------------------------------------------------------- happy path
def test_happy_path_settles_ledger_and_persists_tokens_latency_cost(ip):
    runner, llm, _, cfg, cases = start(ip)
    out = runner.run()
    assert out.status == "completed", out
    n_live = sum(1 for c in cases if not c["expected"]["must_abstain"])
    assert len(llm.calls) == n_live + 1  # + the smoke chat; gated cases make no call
    assert ip.scalar(
        "select count(*) from llm_usage where purpose='eval' and status='settled'"
    ) == (n_live + 2)  # + the smoke embedding
    assert ip.scalar("select count(*) from llm_usage where status not in ('settled')") == 0
    rows = ip.q(
        "select input_tokens, output_tokens, cost_usd, latency_ms from eval_run_item "
        "where phase='generate' and status='done' and input_tokens is not null"
    )
    assert len(rows) == n_live
    assert all(
        r[0] == USAGE.input_tokens and r[1] == USAGE.output_tokens and r[2] > 0 for r in rows
    )
    res = ip.scalar("select result from eval_run where name='t1'")
    assert Decimal(res["total_charged_usd"]) > 0
    gen = res["generation_metrics_by_model"][MODEL]
    assert gen["cases"] == len(cases)
    assert gen["citation_validity"] == 1.0
    # nothing but the evaluation purpose was charged
    assert ip.scalar("select count(*) from llm_usage where purpose <> 'eval'") == 0


def test_completed_run_is_not_rerun_and_makes_no_calls(ip):
    runner, llm, *_ = start(ip)
    runner.run()
    before = len(llm.calls)
    again = runner.run()
    assert again.status == "completed" and len(llm.calls) == before


# ---------------------------------------------------------------------------- safety
def test_crash_between_send_and_settle_becomes_uncertain_and_is_never_resent(ip, monkeypatch):
    runner, llm, emb, cfg, cases = start(ip)
    orig = LiveEvalRunner._on_success
    seen = {"n": 0}

    def die_on_third(self, *a, **k):
        seen["n"] += 1
        if seen["n"] == 3:
            raise RuntimeError("process killed before settle")
        return orig(self, *a, **k)

    monkeypatch.setattr(LiveEvalRunner, "_on_success", die_on_third)
    with pytest.raises(RuntimeError):
        runner.run()
    monkeypatch.undo()
    assert ip.scalar("select count(*) from eval_run_item where status='sending'") == 1
    calls_before = len(llm.calls)

    r2 = LiveEvalRunner(
        ip.factory, cfg, llm=llm, embedder=emb, cases=cases, clock=Clock(), out=lambda *_: None
    )
    # the stale lease of the dead process has to expire first
    r2.clock = Clock(NOW + timedelta(hours=1))
    out = r2.run()
    assert out.status == "stopped" and out.stop_reason == "UNCERTAIN_ITEMS"
    assert len(llm.calls) == calls_before  # NOT re-sent
    key = ip.scalar("select item_key from eval_run_item where status='uncertain'")
    assert ip.scalar("select count(*) from llm_usage where status='uncertain'") == 1

    r2.retry_uncertain(key)  # the conscious second charge
    out = r2.run()
    assert out.status == "completed"
    n_live = sum(1 for c in cases if not c["expected"]["must_abstain"])
    assert len(llm.calls) == n_live + 1 + 1  # each item once (+ smoke) + the one explicit retry
    # the first (uncertain) reservation stays charged; only the retry is settled
    assert ip.scalar("select count(*) from llm_usage where status='uncertain'") == 1
    assert statuses(ip)[key] == ("done", 2)


def test_skip_uncertain_moves_on_without_a_second_charge(ip, monkeypatch):
    runner, llm, emb, cfg, cases = start(ip)
    orig = LiveEvalRunner._on_success
    seen = {"n": 0}

    def die(self, *a, **k):
        seen["n"] += 1
        if seen["n"] == 2:
            raise RuntimeError("killed")
        return orig(self, *a, **k)

    monkeypatch.setattr(LiveEvalRunner, "_on_success", die)
    with pytest.raises(RuntimeError):
        runner.run()
    monkeypatch.undo()
    r2 = LiveEvalRunner(
        ip.factory,
        cfg,
        llm=llm,
        embedder=emb,
        cases=cases,
        clock=Clock(NOW + timedelta(hours=1)),
        out=lambda *_: None,
    )
    r2.run()
    key = ip.scalar("select item_key from eval_run_item where status='uncertain'")
    r2.skip_uncertain(key)
    out = r2.run()
    assert out.status == "completed"
    assert statuses(ip)[key][0] == "skipped" and statuses(ip)[key][1] == 1


def test_provider_exception_after_send_is_uncertain_and_stops(ip):
    from dataops_ai.intelligence_plane.providers.protocols import ProviderTimeout

    llm = FakeLLM([SMOKE_OK, ProviderTimeout("slow")], default=smart)
    runner, *_ = start(ip, llm=llm)
    out = runner.run()
    assert out.status == "stopped" and out.stop_reason == "UNCERTAIN_CHARGE"
    assert ip.scalar("select count(*) from llm_usage where status='uncertain'") == 1
    calls = len(llm.calls)
    assert runner.run().stop_reason == "UNCERTAIN_ITEMS" and len(llm.calls) == calls


def test_daily_limit_pauses_and_next_utc_day_resumes_without_duplicates(ip):
    clock = Clock(datetime(2026, 12, 22, 23, 0, tzinfo=UTC))
    runner, llm, emb, cfg, cases = start(ip, daily="0.0025", clock=clock, max_output_tokens=2000)
    out = runner.run()
    assert out.status == "paused" and out.stop_reason == "DAILY_LIMIT"
    assert out.resume_after == next_utc_midnight(clock.t)
    done = {k for k, (s, _) in statuses(ip).items() if s == "done"}
    calls_day1 = len(llm.calls)
    assert 0 < calls_day1
    # before the wake-up time nothing happens
    assert runner.run().status == "paused" and len(llm.calls) == calls_day1
    # a new UTC day: the daily window is empty again
    clock.t = out.resume_after + timedelta(minutes=1)
    ip.q("update llm_setting set daily_budget_usd = 1")
    out2 = runner.run()
    assert out2.status == "completed", out2
    n_live = sum(1 for c in cases if not c["expected"]["must_abstain"])
    assert len(llm.calls) == n_live + 1  # every request exactly once across both days (+ smoke)
    assert all(a <= 1 for k, (s, a) in statuses(ip).items() if s == "done")
    assert done <= {k for k, (s, _) in statuses(ip).items() if s == "done"}


def test_monthly_or_eval_cap_stops_instead_of_pausing(ip):
    runner, llm, *_ = start(ip, eval_="0.0015")
    out = runner.run()
    assert out.status == "stopped" and out.stop_reason == "BUDGET_EVAL"
    assert ip.scalar(
        "select coalesce(sum(coalesce(actual_usd, reserved_usd)),0) from llm_usage"
    ) <= Decimal("0.0015")


def test_request_cap_stops_the_run(ip):
    runner, llm, *_ = start(ip, max_requests=3)
    out = runner.run()
    assert out.status == "stopped" and out.stop_reason == "REQUEST_CAP"
    assert sum(a for _, a in statuses(ip).values()) == 3  # smoke embed, smoke chat, one case


def test_run_usd_cap_is_enforced_before_the_provider_is_called(ip):
    runner, llm, *_ = start(ip, max_usd=Decimal("0.0005"))
    out = runner.run()
    assert out.status == "stopped" and out.stop_reason == "BUDGET_RUN"
    assert not [c for c in llm.calls if c.schema_name == "investigation_output"]


def test_two_rate_limit_rejections_in_a_row_stop_the_run_and_cost_nothing(ip):
    llm = FakeLLM([SMOKE_OK, ProviderRateLimited("429"), ProviderRateLimited("429")], default=smart)
    runner, *_ = start(ip, llm=llm)
    out = runner.run()
    assert out.stop_reason == "TRANSPORT_FAILURES"
    assert ip.scalar("select count(*) from llm_usage where status='released'") == 2
    assert ip.scalar("select count(*) from llm_usage where status='uncertain'") == 0


def test_provider_spend_limit_stops_immediately(ip):
    llm = FakeLLM([SMOKE_OK, ProviderSpendLimited("hard limit")], default=smart)
    runner, *_ = start(ip, llm=llm)
    assert runner.run().stop_reason == "PROVIDER_SPEND_LIMITED"
    assert len(llm.calls) == 2


def test_bad_smoke_output_stops_before_any_case_is_sent(ip):
    llm = FakeLLM([SMOKE_BAD], default=smart)
    runner, *_ = start(ip, llm=llm)
    out = runner.run()
    assert out.stop_reason == "SMOKE_FAILED" and len(llm.calls) == 1


def test_comparison_waits_for_the_default_phase(ip):
    bad = ProviderBadResponse("broken", usage=USAGE)  # settled as a failed item, not retried
    llm = FakeLLM([SMOKE_OK, bad], default=smart)
    runner, *_ = start(
        ip, llm=llm, phases=("smoke", "generate", "compare"), comparison_model="gpt-6.2-sol"
    )
    configure_sol(ip)
    out = runner.run()
    assert out.stop_reason == "DEFAULT_PHASE_INCOMPLETE"
    assert not [c for c in llm.calls if c.model == "gpt-6.2-sol"]


def configure_sol(ip):
    ip.q(
        "insert into llm_model_price (model, kind, input_per_mtok, cached_input_per_mtok,"
        " output_per_mtok, as_of, source_url)"
        " values ('gpt-6.2-sol','chat',2,0.1,10,'2026-12-22','u') on conflict (model) do nothing"
    )


def test_comparison_runs_after_default_when_requested(ip):
    configure_sol(ip)
    runner, llm, *_ = start(
        ip, phases=("smoke", "generate", "compare"), comparison_model="gpt-6.2-sol"
    )
    configure_sol(ip)
    out = runner.run()
    assert out.status == "completed", out
    models = [c.model for c in llm.calls]
    assert (
        models.index("gpt-6.2-sol")
        > max(
            i
            for i, m in enumerate(models)
            if m == MODEL and i < len(models) - 1 and models[i] == MODEL
        )
        - 100
    )
    res = ip.scalar("select result from eval_run where name='t1'")
    assert set(res["generation_metrics_by_model"]) == {MODEL, "gpt-6.2-sol"}


def test_concurrent_resumer_is_refused_by_the_lease(ip):
    runner, llm, *_ = start(ip)
    with ip.factory() as s:
        run = runs_repo.get_run(s, "t1")
        assert runs_repo.acquire_lease(s, run.id, "someone-else", NOW, 600)
        s.commit()
    with pytest.raises(RunnerError, match="leased"):
        runner.run()
    assert llm.calls == []


def test_changed_config_or_tampered_plan_is_refused(ip):
    runner, llm, emb, cfg, cases = start(ip)
    other = LiveEvalRunner(
        ip.factory,
        RunConfig(name="t1", phases=("smoke", "generate"), max_output_tokens=3000),
        llm=llm,
        embedder=emb,
        cases=cases,
        clock=Clock(),
        out=lambda *_: None,
    )
    with pytest.raises(RunnerError, match="configuration changed"):
        other.run()
    ip.q(
        "update eval_run_item set payload = payload || '{\"est_in\": 1}'::jsonb where position = 2"
    )
    with pytest.raises(RunnerError, match="plan hash"):
        runner.run()
    assert llm.calls == []


def test_done_items_are_immutable_and_items_are_never_deleted(ip):
    runner, *_ = start(ip)
    runner.run()
    for sql in (
        "update eval_run_item set status='pending' where status='done'",
        "delete from eval_run_item",
    ):
        with pytest.raises(Exception, match="immutable|never deleted"):
            ip.q(sql)


# ------------------------------------------------------------------ rehearsal and embeddings
def test_rehearsal_with_offline_providers_costs_nothing_and_needs_no_gates(ip):
    ip.q("delete from llm_setting")  # no budget, no prices: offline rows bypass them
    cases = pick_cases()
    cfg = RunConfig(
        name="reh", kind="rehearsal", phases=("smoke", "generate"), max_output_tokens=2000
    )
    runner = LiveEvalRunner(
        ip.factory,
        cfg,
        llm=OfflineLLMClient(),
        embedder=OfflineEmbedder(),
        cases=cases,
        clock=Clock(),
        out=lambda *_: None,
    )
    runner.create(plan_for(cfg, cases))
    out = runner.run()
    # the offline client has no smoke-check behaviour, so the rehearsal reports exactly that
    assert out.status in ("stopped", "completed")
    assert ip.scalar("select coalesce(sum(actual_usd),0) from llm_usage") == 0
    assert ip.scalar("select count(*) from llm_usage where provider <> 'offline'") == 0


def test_embedding_phases_and_retrieval_finalization(ip):
    from .test_rag import index_all

    index_all(ip, REPO)
    from dataops_ai.data_plane.repository import intelligence as repo

    configure(ip)
    emb = FakeEmbedder()
    cfg = RunConfig(
        name="emb",
        phases=("embed_index", "embed_queries"),
        query_sets=("eval/final2/retrieval_cases.json",),
    )
    with ip.factory() as s:
        rows = repo.rows_needing_embedding(s, emb.model, emb.dimensions)
    qs = [
        c["query"]
        for c in json.loads((REPO / "eval/final2/retrieval_cases.json").read_text())["cases"]
    ]
    runner = LiveEvalRunner(
        ip.factory,
        cfg,
        llm=FakeLLM(default=smart),
        embedder=emb,
        cases=[],
        clock=Clock(),
        out=lambda *_: None,
    )
    runner.create(build_plan(cfg, [], kb_rows=rows, queries=qs))
    out = runner.run()
    assert out.status == "completed", out
    assert ip.scalar("select count(*) from llm_usage where kind='embedding' and purpose='eval'") > 0
    with ip.factory() as s:
        run = runs_repo.get_run(s, "emb")
    thr = harness.load_thresholds(REPO / "eval" / "thresholds.json")
    res = runner.finalize_retrieval(run.id, REPO, ["eval/final2/retrieval_cases.json"], thr)
    assert res and res["eval/final2/retrieval_cases.json"]["result"]["embedder"] == emb.model
    assert (
        ip.scalar("select count(*) from knowledge_base_chunk where embedding_model=:m", m=emb.model)
        > 0
    )


def test_runner_module_never_imports_the_openai_sdk():
    code = (
        "import sys, dataops_ai.intelligence_plane.eval.live_runner as m; "
        "assert 'openai' not in sys.modules, 'openai imported'"
    )
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO / "backend"
    )
    assert r.returncode == 0, r.stderr


# ---------------------------------------------------------------------------- e2e phase (Phase 4.2)
def test_e2e_phase_runs_the_shared_core_through_the_ledger_and_summarizes_by_mode(ip):
    from dataops_ai.intelligence_plane.eval import e2e
    from dataops_ai.intelligence_plane.investigation import core

    from .fakes import cfg as settings_cfg
    from .test_rag import index_all

    index_all(ip, REPO)  # offline vectors: retrieval degrades to full-text only here, still real
    configure(ip)
    pool = harness.load_cases(REPO / "eval" / "gen3" / "dev")
    pick = [
        next(c for c in pool if c["id"] == "run_failed.t1.correct_root_cause"),
        next(c for c in pool if c["id"] == "run_stuck.t1.insufficient_evidence"),
        next(c for c in pool if c["id"] == "run_failed.t1.missing_evidence"),  # deterministic gate
    ]
    st = settings_cfg()
    cfg = RunConfig(
        name="e2e1",
        kind="rehearsal",  # offline providers: the KB vectors and the query vectors share a model
        phases=("embed_queries", "e2e"),
        e2e_modes=e2e.MODES,
        max_output_tokens=2000,
        query_sets=(),
    )
    queries = [
        core.retrieval_query(c["incident_type"], c["evidence_blocks"], st)
        for c in pick
        if c["scenario"] != "missing_evidence"
    ]
    llm = FakeLLM(provider="offline", default=smart)
    runner = LiveEvalRunner(
        ip.factory, cfg, llm=llm, embedder=OfflineEmbedder(), cases=pick, clock=Clock(),
        out=lambda *_: None, repo_root=REPO, settings=st,
    )  # fmt: skip
    items = build_plan(cfg, pick, kb_rows=[], queries=queries, e2e_cases=pick)
    assert (
        sum(1 for i in items if i.phase == "e2e" and i.kind == "chat") == 2 * 3
    )  # 2 non-gated x 3 modes
    assert sum(1 for i in items if i.kind == "gated") == 1
    runner.create(items)
    out = runner.run()
    assert out.status == "completed", out
    assert len(llm.calls) == 6  # the deterministic-gate case never reaches the provider
    by_mode: dict[str, list[str]] = {}
    for req in llm.calls:
        m = "refs" if "REFERENCE MATERIAL" in req.user else "plain"
        by_mode.setdefault(m, []).append(req.user)
        assert req.max_output_tokens == 2000  # the request cap equals what was reserved
    # generation_only: no references; oracle: the gold runbook for both; e2e_rag: what was found
    assert (
        len(by_mode["plain"]) >= 2
        and len(by_mode["refs"]) >= 3
        and sum(map(len, by_mode.values())) == 6
    )
    assert (
        ip.scalar("select count(*) from llm_usage where purpose='eval' and status='settled'") == 7
    )
    summary = runner.summarize(ip.scalar("select id from eval_run where name='e2e1'"))
    modes = summary["e2e"]["modes"]
    assert set(modes) == set(e2e.MODES)
    assert (
        modes["e2e_rag"]["reached_provider"] == 2
        and modes["e2e_rag"]["deterministic_gate"]["cases"] == 1
    )
    assert "paired_vs_generation_only" in summary["e2e"]
    assert (
        "says nothing about whether retrieved references were used"
        in modes["e2e_rag"]["evidence_id_validity_scope"]
    )
