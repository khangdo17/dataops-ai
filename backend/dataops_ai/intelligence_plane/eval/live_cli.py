"""``eval live`` / ``eval live-status``: plan, rehearse, smoke-test and run the live evaluation.

Nothing here talks to a provider unless EVERY gate holds (explicit flag, INTELLIGENCE_ENABLED,
LLM_PROVIDER=openai + LLM_LIVE_ENABLED, key present in the environment, price row, budgets, a
positive evaluation cap). ``--plan`` and ``--rehearsal`` never need (or use) a key.
"""

from __future__ import annotations

import json
import os
import socket
import uuid
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.data_plane.repository import eval_runs as runs_repo
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.intelligence_plane.budget.errors import NoPrice
from dataops_ai.intelligence_plane.budget.pricing import require_price
from dataops_ai.intelligence_plane.eval import harness
from dataops_ai.intelligence_plane.eval.live_runner import (
    LiveEvalRunner,
    RunConfig,
    RunnerError,
    build_plan,
    plan_cost_bound,
)
from dataops_ai.intelligence_plane.investigation.service import live_blockers
from dataops_ai.intelligence_plane.providers.offline import OfflineEmbedder, OfflineLLMClient
from dataops_ai.intelligence_plane.settings import IntelSettings

Out = Callable[[str], None]
DEFAULT_QUERY_SETS = ("eval/final2/retrieval_cases.json",)


def add_arguments(ev) -> None:
    ev.add_argument(
        "--plan", action="store_true", help="live: print the plan and its worst-case cost; no calls"
    )
    ev.add_argument(
        "--rehearsal",
        action="store_true",
        help="live: run end to end with the OFFLINE providers (cost 0)",
    )
    ev.add_argument(
        "--smoke", action="store_true", help="live: only the 2-request smoke test (separate run)"
    )
    ev.add_argument("--run-name", default=None)
    ev.add_argument("--chat-model", default=None, help="default: LLM_MODEL_INVESTIGATION")
    ev.add_argument(
        "--include-comparison",
        action="store_true",
        help="after the default model, 4 cases with LLM_MODEL_INVESTIGATION_ALT",
    )
    ev.add_argument("--comparison-model", default=None)
    ev.add_argument("--max-requests", type=int, default=200)
    ev.add_argument("--max-usd", default="3")
    ev.add_argument("--max-input-tokens", type=int, default=12000)
    ev.add_argument("--max-output-tokens", type=int, default=8000)
    ev.add_argument(
        "--retry-uncertain",
        metavar="ITEM_KEY",
        default=None,
        help="live: pay again for one item whose outcome is unknown",
    )
    ev.add_argument(
        "--skip-uncertain",
        metavar="ITEM_KEY",
        default=None,
        help="live: give up on one item whose outcome is unknown",
    )


def _config(args, settings: IntelSettings, *, kind: str, phases: tuple[str, ...]) -> RunConfig:
    name = args.run_name or (
        "live-smoke" if args.smoke else "rehearsal" if kind == "rehearsal" else "live-eval-1"
    )
    comparison = None
    if args.include_comparison and not args.smoke and kind == "live":
        comparison = args.comparison_model or settings.llm_model_investigation_alt
        phases = (*phases, "compare")
    return RunConfig(
        name=name,
        kind=kind,
        chat_model=args.chat_model or settings.llm_model_investigation,
        comparison_model=comparison,
        embedding_model=settings.llm_model_embedding,
        embedding_dimensions=settings.embedding_dimensions,
        phases=phases,
        max_requests=args.max_requests,
        max_usd=Decimal(args.max_usd),
        max_input_tokens=args.max_input_tokens,
        max_output_tokens=args.max_output_tokens,
        reasoning_effort=settings.llm_reasoning_effort,
        timeout_seconds=settings.llm_timeout_seconds,
        query_sets=DEFAULT_QUERY_SETS,
    )


def _phases(args, kind: str) -> tuple[str, ...]:
    if args.smoke:
        return ("smoke",)
    if kind == "rehearsal":
        return ("embed_index", "embed_queries", "generate")
    return ("embed_index", "embed_queries", "generate")


def _queries(root: Path, cfg: RunConfig) -> list[str]:
    qs: list[str] = []
    for rel in cfg.query_sets:
        qs += [c["query"] for c in json.loads((root / rel).read_text(encoding="utf-8"))["cases"]]
    return qs


def _plan_items(session: Session, cfg: RunConfig, root: Path, embed_model: str, dims: int):
    cases = harness.load_cases(root / "eval" / "cases")
    rows = (
        repo.rows_needing_embedding(session, embed_model, dims)
        if "embed_index" in cfg.phases
        else []
    )
    queries = _queries(root, cfg) if "embed_queries" in cfg.phases else []
    return cases, build_plan(cfg, cases, kb_rows=rows, queries=queries)


def _gates(args, factory, settings, clock) -> list[str]:
    from dataops_ai.intelligence_plane.providers.openai_client import api_key_present

    reasons: list[str] = []
    if not args.approve_live:
        reasons.append("MISSING_FLAG --i-approve-live-spend")
    if not settings.intelligence_enabled:
        reasons.append("INTELLIGENCE_DISABLED")
    if not api_key_present():
        reasons.append("NO_API_KEY")
    with factory() as s:
        reasons += [r for r in live_blockers(s, settings, clock()) if r not in reasons]
        setting = repo.get_setting(s)
        if setting is None or Decimal(setting.eval_budget_usd) <= 0:
            reasons.append("EVAL_BUDGET_NOT_SET")
    return reasons


def _print_plan(out: Out, cfg: RunConfig, items, session: Session) -> None:
    def price_of(model: str, kind: str):
        return require_price(repo.get_price(session, model), kind)

    out(
        f"run: {cfg.name} ({cfg.kind})  chat model: {cfg.chat_model}"
        + (f"  comparison: {cfg.comparison_model}" if cfg.comparison_model else "")
        + f"  embeddings: {cfg.embedding_model}"
    )
    phase_counts: dict[str, int] = {}
    for it in items:
        phase_counts[it.phase] = phase_counts.get(it.phase, 0) + (0 if it.kind == "gated" else 1)
    out(f"requests per phase (gated cases make no call): {json.dumps(phase_counts)}")
    out(
        f"caps: max_requests={cfg.max_requests} max_usd={cfg.max_usd} "
        f"max_input_tokens={cfg.max_input_tokens} max_output_tokens={cfg.max_output_tokens}"
    )
    if cfg.kind == "rehearsal":
        out("rehearsal: offline providers, cost 0")
        return
    try:
        out(
            "worst-case cost (list prices in the DB, same arithmetic as the reservation): "
            + json.dumps(plan_cost_bound(items, price_of), indent=1)
        )
    except NoPrice as exc:
        out(f"worst-case cost unavailable: {exc.code} {exc.detail} (run `llm prices import`)")


def eval_live(
    args,
    factory: sessionmaker[Session],
    settings: IntelSettings,
    out: Out,
    clock: Callable[[], datetime],
    root: Path,
) -> int:
    if args.retry_uncertain or args.skip_uncertain:
        return _resolve_uncertain(args, factory, settings, out, clock, root)
    kind = "rehearsal" if args.rehearsal else "live"
    cfg = _config(args, settings, kind=kind, phases=_phases(args, kind))
    if args.plan:
        with factory() as s:
            _, items = _plan_items(s, cfg, root, cfg.embedding_model, cfg.embedding_dimensions)
            _print_plan(out, cfg, items, s)
        out("plan only: no provider call, nothing was written")
        return 0
    if kind == "live":
        reasons = _gates(args, factory, settings, clock)
        if reasons:
            out("REFUSED: live evaluation needs every gate: " + ", ".join(reasons))
            return 1
        from dataops_ai.intelligence_plane.providers.factory import make_embedder, make_llm

        llm, embedder = make_llm(settings), make_embedder(settings)
    else:
        llm, embedder = OfflineLLMClient(), OfflineEmbedder()
        cfg = _config(args, settings, kind="rehearsal", phases=_phases(args, "rehearsal"))
    cases = harness.load_cases(root / "eval" / "cases")
    runner = LiveEvalRunner(
        factory,
        cfg,
        llm=llm,
        embedder=embedder,
        cases=cases,
        clock=clock,
        out=out,
        owner=f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}",
        repo_root=root,
    )
    try:
        with factory() as s:
            existing = runs_repo.get_run(s, cfg.name)
            if existing is None:
                _, items = _plan_items(s, cfg, root, embedder.model, embedder.dimensions)
                _print_plan(out, cfg, items, s)
        if existing is None:
            runner.create(items)
            out(f"created run {cfg.name!r} with {len(items)} items")
        else:
            out(f"resuming run {cfg.name!r} (status {existing.status})")
        outcome = runner.run()
    except RunnerError as exc:
        out(f"REFUSED: {exc}")
        return 1
    out(
        f"run {cfg.name!r}: {outcome.status}"
        + (f" ({outcome.stop_reason})" if outcome.stop_reason else "")
        + (f", resume after {outcome.resume_after.isoformat()}" if outcome.resume_after else "")
    )
    if outcome.status == "completed":
        _report(runner, factory, cfg, root, out)
        return 0
    return 3 if outcome.status == "paused" else 1


def _report(runner: LiveEvalRunner, factory, cfg: RunConfig, root: Path, out: Out) -> None:
    with factory() as s:
        run = runs_repo.get_run(s, cfg.name)
        if run is None:
            return
        run_id, result = run.id, dict(run.result or {})
    thr = harness.load_thresholds(root / "eval" / "thresholds.json")
    retrieval = runner.finalize_retrieval(run_id, root, list(cfg.query_sets), thr)
    if retrieval is not None:
        result["retrieval_with_run_embeddings"] = retrieval
        result["retrieval_note"] = (
            "knowledge-base vectors now come from this run's embedding model; re-run "
            "`kb index --offline --synthetic` to restore the offline vectors"
        )
    if cfg.kind == "live" and "smoke" not in cfg.phases:  # the smoke run is console-only
        dest = root / "eval" / "live_results"
        dest.mkdir(exist_ok=True)
        (dest / f"{cfg.name}.json").write_text(
            json.dumps({"config": cfg.to_dict(), "result": result}, indent=1, default=str),
            encoding="utf-8",
        )
        out(f"results written to eval/live_results/{cfg.name}.json (synthetic data only)")
    out(json.dumps(result, indent=1, default=str)[:6000])


def _resolve_uncertain(args, factory, settings, out, clock, root: Path) -> int:
    kind = "rehearsal" if args.rehearsal else "live"
    cfg = _config(args, settings, kind=kind, phases=_phases(args, kind))
    runner = LiveEvalRunner(
        factory,
        cfg,
        llm=OfflineLLMClient(),
        embedder=OfflineEmbedder(),
        cases=harness.load_cases(root / "eval" / "cases"),
        clock=clock,
        out=out,
    )
    try:
        if args.retry_uncertain:
            runner.retry_uncertain(args.retry_uncertain)
            out(
                f"{args.retry_uncertain}: will be sent again on the next resume (a second charge; "
                "the earlier uncertain reservation stays charged until `llm usage reconcile`)"
            )
        else:
            runner.skip_uncertain(args.skip_uncertain)
            out(f"{args.skip_uncertain}: skipped (its reservation stays charged until reconciled)")
    except RunnerError as exc:
        out(f"REFUSED: {exc}")
        return 1
    return 0


def eval_live_status(args, factory: sessionmaker[Session], out: Out) -> int:
    with factory() as s:
        runs = [r for r in runs_repo.list_runs(s) if not args.run_name or r.name == args.run_name]
        if not runs:
            out("no evaluation runs")
            return 0
        for r in runs:
            items = runs_repo.items_of(s, r.id)
            counts: dict[str, int] = {}
            for i in items:
                counts[i.status] = counts.get(i.status, 0) + 1
            out(
                json.dumps(
                    {
                        "name": r.name,
                        "kind": r.kind,
                        "status": r.status,
                        "stop_reason": r.stop_reason,
                        "resume_after": r.resume_after.isoformat() if r.resume_after else None,
                        "items": counts,
                        "charged_usd": str(runs_repo.run_spend(s, items)),
                        "requests_made": sum(i.attempts for i in items),
                        "uncertain": [i.item_key for i in items if i.status == "uncertain"],
                    }
                )
            )
    return 0


__all__: list[Any] = ["add_arguments", "eval_live", "eval_live_status"]
