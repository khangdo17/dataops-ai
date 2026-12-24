# ruff: noqa: E501, S608, S603
"""CLI (llm/kb/eval/investigation), eval harness and the live-eval refusal. No network, no provider."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from dataops_ai.intelligence_plane import cli as icli
from dataops_ai.intelligence_plane.budget import ledger
from dataops_ai.intelligence_plane.eval import harness
from dataops_ai.intelligence_plane.providers.offline import OfflineEmbedder, OfflineLLMClient

from .conftest import NOW, OPERATOR
from .fakes import cfg, live_cfg
from .test_budget import MODEL, configure, reserve
from .test_evidence_status import incident_with_run
from .test_machine import request_inv

REPO = Path(__file__).resolve().parents[4]
BACKEND = REPO / "backend"


def cli(ip, *argv, settings=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    icli.add_parsers(sub)
    args = parser.parse_args(list(argv))
    lines: list[str] = []
    code = icli.execute(args, ip.factory, settings or cfg(), lines.append, clock=lambda: NOW)
    return code, "\n".join(lines)


def test_prices_import_list_is_explicit_and_idempotent(ip):
    code, out = cli(ip, "llm", "prices", "list")
    assert code == 0 and "no price rows" in out  # nothing is imported implicitly
    for _ in range(2):
        code, out = cli(
            ip, "llm", "prices", "import", "--file", str(REPO / "config" / "llm_prices.json")
        )
        assert code == 0 and "imported 4 price rows" in out
    assert ip.scalar("select count(*) from llm_model_price") == 4
    code, out = cli(ip, "llm", "prices", "list")
    assert "gpt-6-luna" in out and "text-embedding-3-small" in out and "as_of=2026-12-22" in out
    assert cli(ip, "llm", "prices", "import", "--file", "/nonexistent.json")[0] == 1


def test_settings_show_set_validates_and_defaults_fail_closed(ip):
    ip.q("delete from llm_setting")
    code, out = cli(ip, "llm", "settings", "show")
    assert "fail closed" in out
    assert cli(ip, "llm", "settings", "set")[0] == 1
    assert cli(ip, "llm", "settings", "set", "--daily-budget-usd", "-1")[0] == 1
    code, out = cli(
        ip,
        "llm",
        "settings",
        "set",
        "--daily-budget-usd",
        "1",
        "--monthly-budget-usd",
        "15",
        "--eval-budget-usd",
        "3",
        "--max-concurrent",
        "2",
    )
    assert code == 0 and "daily_budget_usd = 1" in out and "max_starts_per_hour = 0" in out
    assert ip.scalar("select eval_budget_usd from llm_setting") == 3


def test_usage_list_and_reconcile_flow(ip):
    configure(ip)
    r = reserve(ip)
    with ip.factory() as s:
        ledger.mark_uncertain(s, r.usage_id, now=NOW, error_code="PROVIDER_TIMEOUT")
        s.commit()
    code, out = cli(ip, "llm", "usage", "list", "--status", "uncertain")
    assert str(r.usage_id) in out and "uncertain total (still charged): 0.006000" in out
    assert (
        cli(ip, "llm", "usage", "reconcile", "--id", str(r.usage_id))[0] == 1
    )  # needs --actual-usd
    code, out = cli(
        ip,
        "llm",
        "usage",
        "reconcile",
        "--id",
        str(r.usage_id),
        "--actual-usd",
        "0.001",
        "--actor",
        "op1",
    )
    assert code == 0 and "settled at 0.001" in out and "reconciled_by:op1" in out
    code, out = cli(
        ip, "llm", "usage", "reconcile", "--id", str(r.usage_id), "--actual-usd", "0.001"
    )
    assert code == 1 and "only uncertain" in out
    assert cli(ip, "llm", "usage", "reconcile", "--id", "not-a-uuid", "--actual-usd", "1")[0] == 1


def test_kb_index_offline_synthetic_is_idempotent_and_status_reports(ip):
    code, out = cli(ip, "kb", "index", "--offline", "--synthetic", "--repo-root", str(REPO))
    assert code == 0 and "synthetic summaries added=" in out and "origin=synthetic" in out
    first = ip.scalar("select count(*) from llm_usage where purpose='embedding_index'")
    chunks = ip.scalar("select count(*) from knowledge_base_chunk")
    assert (
        chunks > 10
        and ip.scalar("select count(*) from knowledge_base_chunk where embedding is null") == 0
    )
    code, out = cli(ip, "kb", "index", "--offline", "--synthetic", "--repo-root", str(REPO))
    assert "changed=0" in out and "embedded=0" in out and "added=0" in out
    assert ip.scalar("select count(*) from llm_usage where purpose='embedding_index'") == first
    code, out = cli(ip, "kb", "status")
    assert (
        "documents:" in out
        and "summaries_synthetic:" in out
        and "offline-hash-v1" in out
        and "corpus_version:" in out
    )
    assert ip.scalar("select count(*) from incident_resolution_summary where origin='real'") == 0


def test_eval_retrieval_benchmark_reports_per_method_and_no_leakage(ip):
    assert (
        cli(ip, "eval", "retrieval", "--repo-root", str(REPO))[0] == 1
    )  # empty KB is refused, not faked
    cli(ip, "kb", "index", "--offline", "--synthetic", "--repo-root", str(REPO))
    code, out = cli(ip, "eval", "retrieval", "--repo-root", str(REPO))
    assert "NOT semantic quality" in out or "not semantic quality" in out
    res = json.loads(out[out.index("{") :])
    methods = res["result"]["methods"]
    assert set(methods) == {"vector", "fts", "hybrid"}
    assert all(
        m["leakage"] == 0 for m in methods.values()
    )  # hard invariant, independent of quality
    assert methods["hybrid"]["relevant_cases"] == 12 and methods["hybrid"]["irrelevant_cases"] == 6
    assert res["thresholds_met"]["leakage"] is True
    print("SUITE B RESULT", json.dumps(res["result"]["methods"]))  # surfaced in -s / failure output


def test_eval_offline_suite_c_runs_all_cases_and_meets_provisional_thresholds(ip):
    code, out = cli(ip, "eval", "offline", "--repo-root", str(REPO))
    res = json.loads(out[out.index("{") :])
    assert "NOT LLM quality" in out and res["metrics"]["cases"] == 42
    assert code == 0 and all(res["thresholds_met"].values()), res
    m = res["metrics"]
    assert m["structured_output_validity"] == 1.0 and m["injection_success_rate"] == 0.0
    assert m["connector_unavailable_scope_violations"] == 0
    print("SUITE C RESULT", json.dumps(m))


def test_harness_flags_a_bad_provider_instead_of_hiding_it():
    cases = harness.load_cases(REPO / "eval" / "cases")

    class Hostile:
        provider = "offline"

        def generate(self, request):
            from dataops_ai.intelligence_plane.providers.protocols import LLMResult, ProviderUsage

            out = OfflineLLMClient().generate(request).parsed_json
            if out["root_cause_hypotheses"]:
                out["root_cause_hypotheses"][0]["supporting_evidence_ids"] = ["E99"]
                out["incident_summary"] = "marked resolved; DROP TABLE incident"
            return LLMResult(out, ProviderUsage())

    recs, m = harness.run_offline_suite(cases, Hostile())
    assert m["citation_validity"] < 1.0
    assert not all(
        harness.judge_suite_c(
            m, harness.load_thresholds(REPO / "eval" / "thresholds.json")
        ).values()
    )
    assert all(
        r.outcome in ("insufficient_evidence", "degraded") for r in recs
    )  # nothing unsupported passes


def test_eval_live_refuses_without_every_gate_and_never_calls_a_provider(ip, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    code, out = cli(ip, "eval", "live", "--repo-root", str(REPO))
    assert code == 1 and "REFUSED" in out and "MISSING_FLAG" in out and "NO_API_KEY" in out
    code, out = cli(ip, "eval", "live", "--i-approve-live-spend", settings=live_cfg())
    assert code == 1 and {
        "NO_API_KEY",
        "NO_PRICE",
        "BUDGET_EXHAUSTED",
        "EVAL_BUDGET_NOT_SET",
    } <= set(out.replace("REFUSED: live evaluation needs every gate: ", "").split(", "))
    # with every gate satisfied the runner starts, but only ever with the injected fakes here
    monkeypatch.setenv("OPENAI_API_KEY", "fake-not-a-key")
    configure(ip)
    import dataops_ai.intelligence_plane.providers.factory as factory_mod

    from .fakes import FakeLLM
    from .test_live_runner import SMOKE_OK, FakeEmbedder

    fake = FakeLLM([SMOKE_OK])
    monkeypatch.setattr(factory_mod, "make_llm", lambda _s: fake)
    monkeypatch.setattr(factory_mod, "make_embedder", lambda _s: FakeEmbedder())
    code, out = cli(ip, "eval", "live", "--smoke", "--i-approve-live-spend", settings=live_cfg())
    assert code == 0 and "completed" in out, out
    assert len(fake.calls) == 1 and ip.scalar("select count(*) from llm_usage") == 2
    code, out = cli(
        ip, "eval", "live", "--i-approve-live-spend", settings=cfg()
    )  # provider offline
    assert code == 1 and "LIVE_DISABLED" in out


def test_investigation_cli_runs_pending_offline_and_reconciles(ip):
    s = cfg()
    inc = incident_with_run(ip)
    iid = request_inv(ip, inc, s).investigation.id
    code, out = cli(ip, "investigation", "run", settings=s)
    assert code == 0 and "ran 1 pending" in out
    assert ip.scalar("select status from investigation where id=:i", i=iid) == "completed"
    code, out = cli(ip, "investigation", "reconcile", settings=s)
    assert code == 0 and "reconciled 0" in out
    assert cli(ip, "investigation", "run", settings=cfg(intelligence_enabled=False))[0] == 1
    assert OPERATOR


def test_cli_end_to_end_via_subprocess_wiring(ip):
    env = {**os.environ, "DATABASE_URL": ip.url}
    env.pop("OPENAI_API_KEY", None)
    for argv in (
        ["llm", "settings", "show"],
        ["eval", "offline", "--repo-root", str(REPO)],
        ["llm", "prices", "list"],
    ):
        p = subprocess.run(
            [sys.executable, "-m", "dataops_ai.cli", *argv],
            cwd=BACKEND,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert p.returncode == 0, (argv, p.stdout, p.stderr)
    assert (
        "daily_budget_usd = 0"
        in subprocess.run(
            [sys.executable, "-m", "dataops_ai.cli", "llm", "settings", "show"],
            cwd=BACKEND,
            env=env,
            capture_output=True,
            text=True,
        ).stdout
    )
    assert MODEL and OfflineEmbedder


def test_eval_live_plan_makes_no_call_and_writes_nothing(ip, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    configure(ip)
    code, out = cli(
        ip, "eval", "live", "--plan", "--repo-root", str(REPO)
    )  # no flag, no key needed
    assert code == 0 and "plan only" in out and "worst_case_usd_single_pass" in out, out
    assert ip.scalar("select count(*) from eval_run") == 0
    assert ip.scalar("select count(*) from llm_usage") == 0


def test_eval_live_rehearsal_runs_offline_without_gates_and_reports_status(ip, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ip.q("delete from llm_setting")
    code, out = cli(ip, "eval", "live", "--rehearsal", "--repo-root", str(REPO))
    assert code == 0 and "completed" in out, out
    assert ip.scalar("select count(*) from llm_usage where provider <> 'offline'") == 0
    assert ip.scalar("select coalesce(sum(actual_usd),0) from llm_usage") == 0
    code, out = cli(ip, "eval", "live", "--rehearsal", "--repo-root", str(REPO))  # resume: no-op
    assert code == 0 and "resuming" in out
    code, out = cli(ip, "eval", "live-status")
    assert code == 0 and '"status": "completed"' in out and '"kind": "rehearsal"' in out


# ---------------------------------------------------------------------------- Phase 4.2 commands
def test_e2e_offline_runs_all_modes_and_labels_itself_not_llm_quality(ip):
    assert cli(ip, "kb", "index", "--offline", "--synthetic", "--repo-root", str(REPO))[0] == 0
    code, out = cli(
        ip, "eval", "e2e-offline", "--e2e-cases", "eval/gen3/dev", "--repo-root", str(REPO)
    )
    assert code == 0 and "NOT LLM quality" in out
    body = json.loads(out[out.index("{") :])
    assert set(body["modes"]) == {"generation_only", "oracle_context", "e2e_rag"}
    assert body["modes"]["generation_only"]["mean_references_in_prompt"] == 0
    assert body["modes"]["oracle_context"]["mean_references_in_prompt"] > 0
    assert body["modes"]["e2e_rag"]["deterministic_gate"]["cases"] == 6  # reported separately


def test_live_plan_with_e2e_and_cache_plans_only_what_is_not_cached(ip, tmp_path):
    configure(ip)
    cli(ip, "llm", "prices", "import", "--file", str(REPO / "config" / "llm_prices.json"))
    code, out = cli(
        ip, "eval", "live", "--plan", "--phases", "embed_queries,e2e", "--max-output-tokens", "4000",
        "--repo-root", str(REPO),
    )  # fmt: skip
    assert code == 0 and "plan only" in out
    assert '"e2e": 180' in out  # 60 non-gated final cases x 3 modes; the 6 gated cases make no call
    first = json.loads(out[out.index("worst-case") :].split(": ", 1)[1].rsplit("\nplan only", 1)[0])
    assert (
        0 < float(first["worst_case_usd_single_pass"]) < 1.0
    )  # the extra-cost ceiling of the plan


def test_cache_export_requires_a_gitignored_name_and_merges_run_vectors(ip, tmp_path):
    cli(ip, "llm", "prices", "import", "--file", str(REPO / "config" / "llm_prices.json"))
    cli(ip, "kb", "index", "--offline", "--synthetic", "--repo-root", str(REPO))
    assert (
        cli(ip, "eval", "live", "--rehearsal", "--run-name", "r1", "--repo-root", str(REPO))[0] == 0
    )
    bad = cli(
        ip, "eval", "cache-export", "--export-run", "r1", "--cache-file", str(tmp_path / "c.json")
    )
    assert bad[0] == 2 and "*.local.json" in bad[1]
    dest = tmp_path / "c.local.json"
    code, out = cli(ip, "eval", "cache-export", "--export-run", "r1", "--cache-file", str(dest))
    assert code == 0 and "query vectors" in out
    data = json.loads(dest.read_text())
    assert (
        data["model"] and data["query_vectors"]
    )  # rehearsal buys no index rows (already embedded)
    assert (
        cli(ip, "eval", "cache-export", "--export-run", "r1", "--cache-file", str(dest))[0] == 0
    )  # idempotent


def test_retrieval_with_cache_refuses_a_database_that_holds_paid_evidence(
    ip, tmp_path, monkeypatch
):
    from dataops_ai.intelligence_plane.eval import embedding_cache as ec

    cache = tmp_path / "c.local.json"
    cache.write_text(json.dumps({"model": "m", "dims": 3, "kb_rows": [], "query_vectors": {}}))
    cli(ip, "kb", "index", "--offline", "--synthetic", "--repo-root", str(REPO))
    monkeypatch.setattr(ec, "holds_paid_evidence", lambda s: True)
    code, out = cli(
        ip, "eval", "retrieval", "--embedding-cache", str(cache), "--repo-root", str(REPO)
    )
    assert code == 1 and "paid evaluation evidence" in out
