"""Operator CLI for the intelligence plane (``llm``, ``kb``, ``eval``, ``investigation``).

Reached through ``python -m dataops_ai.cli``. Nothing here calls a provider unless every live gate
holds; ``eval live`` is deferred and refuses. Output never contains key material.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.data_plane.models import LlmModelPrice, LlmSetting
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.data_plane.repository import registry as registry_repo
from dataops_ai.intelligence_plane.budget import ledger
from dataops_ai.intelligence_plane.budget.errors import BudgetError
from dataops_ai.intelligence_plane.eval import harness, live_cli
from dataops_ai.intelligence_plane.investigation.runtime import IntelligenceRuntime
from dataops_ai.intelligence_plane.investigation.service import live_blockers
from dataops_ai.intelligence_plane.providers.factory import make_embedder
from dataops_ai.intelligence_plane.providers.offline import OfflineEmbedder, OfflineLLMClient
from dataops_ai.intelligence_plane.rag import indexer
from dataops_ai.intelligence_plane.settings import IntelSettings

Out = Callable[[str], None]
SETTING_FIELDS = {
    "daily_budget_usd": ("--daily-budget-usd", Decimal),
    "monthly_budget_usd": ("--monthly-budget-usd", Decimal),
    "eval_budget_usd": ("--eval-budget-usd", Decimal),
    "max_concurrent": ("--max-concurrent", int),
    "max_starts_per_minute": ("--max-starts-per-minute", int),
    "max_starts_per_hour": ("--max-starts-per-hour", int),
    "max_per_incident_per_hour": ("--max-per-incident-per-hour", int),
}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def find_repo_root(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    here = Path.cwd().resolve()
    for cand in (here, *here.parents):
        if (cand / "knowledge").is_dir() and (cand / "docs").is_dir():
            return cand
    return here


def add_parsers(sub: argparse._SubParsersAction) -> None:
    llm = sub.add_parser("llm", help="LLM prices, budgets and the usage ledger (DB-resident)")
    lsub = llm.add_subparsers(dest="llm_cmd", required=True)
    pr = lsub.add_parser("prices", help="import/list model prices")
    pr.add_argument("action", choices=["import", "list"])
    pr.add_argument(
        "--file", default=None, help="prices JSON (default: <repo>/config/llm_prices.json)"
    )
    st = lsub.add_parser("settings", help="show/set budgets and admission limits")
    st.add_argument("action", choices=["show", "set"])
    for flag, typ in SETTING_FIELDS.values():
        st.add_argument(flag, type=typ)
    us = lsub.add_parser("usage", help="inspect the ledger / reconcile uncertain rows")
    us.add_argument("action", choices=["list", "reconcile"])
    us.add_argument("--status", choices=["reserved", "settled", "uncertain", "released"])
    us.add_argument("--limit", type=int, default=50)
    us.add_argument("--id")
    us.add_argument("--actual-usd", dest="actual_usd")
    us.add_argument("--actor", default="cli")

    kb = sub.add_parser("kb", help="knowledge base indexing/status (repo files only)")
    kb.add_argument("action", choices=["index", "status"])
    kb.add_argument("--offline", action="store_true", help="use the offline hashing embedder")
    kb.add_argument("--synthetic", action="store_true", help="also load eval/synthetic_history")
    kb.add_argument("--repo-root", default=None)

    ev = sub.add_parser("eval", help="evaluation suites (reported separately)")
    ev.add_argument(
        "suite",
        choices=["retrieval", "offline", "live", "live-status", "cache-export", "e2e-offline"],
    )
    ev.add_argument("--repo-root", default=None)
    ev.add_argument("--i-approve-live-spend", dest="approve_live", action="store_true")
    ev.add_argument("--json", action="store_true")
    ev.add_argument(
        "--cases-path",
        default=None,
        help="retrieval only: benchmark this case file (the final acceptance run uses "
        "eval/final/retrieval_cases.json; every threshold applies, nothing is informational)",
    )
    ev.add_argument(
        "--use-settings",
        action="store_true",
        help="retrieval: pass the retrieval settings (env) to the retriever, as the runtime does",
    )
    ev.add_argument(
        "--allow-evidence-db",
        action="store_true",
        help="retrieval: allow --embedding-cache on a database that holds paid evaluation evidence",
    )
    ev.add_argument(
        "--heldout",
        action="store_true",
        help="retrieval only: use eval/retrieval_cases_heldout.json (informational)",
    )

    ev.add_argument(
        "--export-run",
        default=None,
        help="cache-export: merge this finished run's paid vectors into --cache-file",
    )
    ev.add_argument(
        "--cache-file", default=None, help="cache-export: a local `*.local.json` (gitignored)"
    )
    live_cli.add_arguments(ev)

    iv = sub.add_parser("investigation", help="reconcile orphans / run pending investigations")
    iv.add_argument("action", choices=["reconcile", "run"])
    iv.add_argument("--limit", type=int, default=100)


def execute(
    args: argparse.Namespace,
    factory: sessionmaker[Session],
    settings: IntelSettings,
    out: Out = print,
    *,
    clock: Callable[[], datetime] = _utcnow,
) -> int:
    try:
        if args.command == "llm":
            return _llm(args, factory, settings, out, clock)
        if args.command == "kb":
            return _kb(args, factory, settings, out, clock)
        if args.command == "eval":
            return _eval(args, factory, settings, out, clock)
        if args.command == "investigation":
            return _investigation(args, factory, settings, out, clock)
    except BudgetError as exc:
        out(f"error: {exc.code}: {exc.detail}")
        return 1
    out(f"error: unknown command {args.command}")
    return 2


# ------------------------------------------------------------------------------------- llm
def _llm(args, factory, settings, out: Out, clock) -> int:
    if args.llm_cmd == "prices":
        return _prices(args, factory, out)
    if args.llm_cmd == "settings":
        return _settings(args, factory, out, clock)
    return _usage(args, factory, out, clock)


def _prices(args, factory, out: Out) -> int:
    with factory() as s:
        if args.action == "list":
            rows = repo.list_prices(s)
            if not rows:
                out("no price rows (live calls are refused: NO_PRICE)")
            for r in rows:
                out(
                    f"{r.model} kind={r.kind} in={r.input_per_mtok} "
                    f"cached={r.cached_input_per_mtok} "
                    f"out={r.output_per_mtok} per Mtok as_of={r.as_of} source={r.source_url}"
                )
            return 0
        path = Path(args.file) if args.file else find_repo_root() / "config" / "llm_prices.json"
        if not path.is_file():
            out(f"error: price file not found: {path}")
            return 1
        data = json.loads(path.read_text(encoding="utf-8"))
        as_of = date.fromisoformat(data["as_of"])
        n = 0
        for p in data["prices"]:
            row = s.get(LlmModelPrice, p["model"])
            vals = {
                "kind": p["kind"],
                "input_per_mtok": Decimal(p["input_per_mtok"]),
                "cached_input_per_mtok": _dec(p.get("cached_input_per_mtok")),
                "output_per_mtok": _dec(p.get("output_per_mtok")),
                "as_of": as_of,
                "source_url": p["source_url"],
                "updated_at": _utcnow(),
            }
            if row is None:
                s.add(LlmModelPrice(model=p["model"], **vals))
            else:
                for k, v in vals.items():
                    setattr(row, k, v)
            n += 1
        s.commit()
        out(f"imported {n} price rows (as_of {as_of}); review them: prices can go stale")
    return 0


def _dec(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def _settings(args, factory, out: Out, clock) -> int:
    with factory() as s:
        row = repo.get_setting(s)
        if args.action == "set":
            changes: dict[str, Any] = {
                k: getattr(args, k) for k in SETTING_FIELDS if getattr(args, k) is not None
            }
            if not changes:
                out("error: nothing to set")
                return 1
            if any(v < 0 for v in changes.values()):
                out("error: values must be >= 0")
                return 1
            if row is None:
                row = LlmSetting(id=1)
                s.add(row)
            for k, v in changes.items():
                setattr(row, k, v)
            row.updated_at = clock()
            s.commit()
        if row is None:
            out("no llm_setting row: every live call is refused (fail closed)")
            return 0
        for k in SETTING_FIELDS:
            out(f"{k} = {getattr(row, k)}")
        out("(0 means refused for live calls; set explicitly after owner approval)")
    return 0


def _usage(args, factory, out: Out, clock) -> int:
    with factory() as s:
        if args.action == "list":
            for u in repo.list_usage(s, status=args.status, limit=args.limit):
                out(
                    f"{u.id} {u.created_at:%Y-%m-%d %H:%M} {u.purpose} {u.provider}:{u.model} "
                    f"{u.status} reserved={u.reserved_usd} actual={u.actual_usd} err={u.error_code}"
                )
            out(f"uncertain total (still charged): {repo.uncertain_total(s)} USD")
            return 0
        if not args.id or args.actual_usd is None:
            out("error: usage reconcile requires --id and --actual-usd")
            return 1
        try:
            import uuid

            row = ledger.reconcile(
                s, uuid.UUID(args.id), Decimal(args.actual_usd), now=clock(), actor=args.actor
            )
        except (ValueError, InvalidOperation) as exc:
            out(f"error: {exc}")
            return 1
        s.commit()
        out(f"reconciled {row.id}: settled at {row.actual_usd} USD ({row.outcome})")
    return 0


# -------------------------------------------------------------------------------------- kb
def _kb(args, factory, settings, out: Out, clock) -> int:
    root = find_repo_root(args.repo_root)
    with factory() as s:
        if args.action == "status":
            for k, v in repo.kb_counts(s).items():
                out(f"{k}: {v}")
            out(f"corpus_version: {repo.corpus_version(s)}")
            models = s.execute(
                sa_text(
                    "select embedding_model, count(*) from knowledge_base_chunk "
                    "where embedding_model is not null group by 1"
                )
            ).all()
            out(
                "embedding models: "
                + (", ".join(f"{m}={n}" for m, n in models) or "none (full-text only)")
            )
            return 0
        embedder = OfflineEmbedder() if args.offline else make_embedder(settings)
        if embedder.provider != "offline":
            blockers = live_blockers(s, settings, clock())
            if blockers:
                out("error: live embedding refused: " + ", ".join(blockers))
                return 1
        slugs = {p.slug for p in registry_repo.list_pipelines(s)}
        sources = indexer.collect_repo_sources(root, slugs) + indexer.render_pipeline_configs(s)
        rep = indexer.index_sources(s, sources, embedder, now=clock)
        out(
            f"documents seen={rep.documents_seen} changed={rep.documents_changed} "
            f"chunks written={rep.chunks_written} embedded={rep.chunks_embedded} "
            f"({embedder.provider})"
        )
        if args.synthetic:
            hist = root / "eval" / "synthetic_history" / "history.json"
            if not hist.is_file():
                out(f"error: synthetic history not found: {hist}")
                return 1
            r2 = indexer.index_synthetic(
                s, indexer.load_synthetic_history(hist), embedder, now=clock
            )
            out(
                f"synthetic summaries added={r2.summaries_added} embedded={r2.chunks_embedded} "
                "(origin=synthetic, labelled, never used for real investigations)"
            )
    return 0


# ------------------------------------------------------------------------------------ eval
def _eval(args, factory, settings, out: Out, clock) -> int:
    root = find_repo_root(args.repo_root)
    thr = harness.load_thresholds(root / "eval" / "thresholds.json")
    if args.suite == "offline":
        cases = harness.load_cases(root / "eval" / "cases")
        _, metrics = harness.run_offline_suite(cases, OfflineLLMClient())
        verdict = harness.judge_suite_c(metrics, thr)
        out("Suite C: offline rule-based baseline (a plumbing baseline, NOT LLM quality)")
        out(json.dumps({"metrics": metrics, "thresholds_met": verdict}, indent=1))
        return 0 if all(verdict.values()) else 1
    if args.suite == "cache-export":
        return live_cli.export_cache(args, factory, out, root)
    if args.suite == "e2e-offline":
        return live_cli.e2e_offline(args, factory, settings, out, root)
    if args.suite == "retrieval":
        from dataops_ai.intelligence_plane.eval.embedding_cache import (
            CachedEmbedder,
            EmbeddingCache,
            apply_to_kb,
            holds_paid_evidence,
        )

        cached = None
        if args.embedding_cache:
            cp = Path(args.embedding_cache)
            cached = EmbeddingCache.load(cp if cp.is_absolute() else root / cp)
            with factory() as s:
                if holds_paid_evidence(s) and not args.allow_evidence_db:
                    out(
                        "error: this database holds paid evaluation evidence; use a scratch "
                        "database (or --allow-evidence-db to only read/apply cached vectors)"
                    )
                    return 1
                out(f"cached vectors applied to the knowledge base: {apply_to_kb(s, cached)}")
        with factory() as s:
            counts = repo.kb_counts(s)
            if not counts["chunks"]:
                out("error: knowledge base is empty; run `kb index --offline --synthetic` first")
                return 1
            res = harness.retrieval_benchmark(
                s,
                Path(args.cases_path)
                if args.cases_path
                else root
                / "eval"
                / ("retrieval_cases_heldout.json" if args.heldout else "retrieval_cases.json"),
                root / "eval" / "synthetic_history" / "history.json",
                CachedEmbedder(cached) if cached else OfflineEmbedder(),
                min_score=settings.retrieval_min_score,
                retrieve_kwargs=_retrieval_kwargs(settings) if args.use_settings else None,
                instruction_guard=bool(args.use_settings and settings.retrieval_instruction_guard),
            )
        if res.get("needs_embedding"):
            out(
                f"warning: {len(res['needs_embedding'])} cleaned query text(s) were not in the "
                "cache; those cases were scored with the uncleaned query vector"
            )
        verdict = harness.judge_suite_b(res, thr)
        out(
            f"Suite B: retrieval benchmark with cached {cached.model} vectors (no provider call)"
            if cached
            else "Suite B: offline retrieval benchmark (hashing embedder: lexical proxy, "
            "not semantic quality)"
        )
        out(json.dumps({"result": res, "thresholds_met": verdict}, indent=1))
        if args.heldout:  # small held-out set: informational; only a leakage failure is an error
            out("held-out set (never tuned on): thresholds shown for information only")
            return 0 if verdict["leakage"] else 1
        return 0 if all(verdict.values()) else 1
    return _eval_live(args, factory, settings, out, clock)


def _retrieval_kwargs(settings: IntelSettings) -> dict[str, Any]:
    """The retriever settings exactly as the runtime passes them (core.retrieve_context)."""
    return dict(
        min_informative_terms=settings.retrieval_min_informative_terms,
        generic_df_ratio=settings.retrieval_generic_df_ratio,
        vector_rel_cut=settings.retrieval_vector_rel_cut,
        type_boost=settings.retrieval_type_boost,
        vector_min_score=settings.retrieval_vector_min_score,
        corroborate_below=settings.retrieval_corroborate_below,
        min_history_slots=settings.retrieval_min_history_slots,
        history_same_type_only=settings.retrieval_history_same_type_only,
        fusion=settings.retrieval_fusion,
        max_history_slots=settings.retrieval_max_history_slots,
    )


def _eval_live(args, factory, settings, out: Out, clock) -> int:
    """Suite D. ``--plan`` / ``--rehearsal`` never use a provider key; a real run needs every gate
    (see ``live_cli``) and is refused otherwise, before any provider object is built."""
    root = find_repo_root(args.repo_root)
    if args.suite == "live-status":
        return live_cli.eval_live_status(args, factory, out)
    return live_cli.eval_live(args, factory, settings, out, clock, root)


# ------------------------------------------------------------------------- investigation
def _investigation(args, factory, settings, out: Out, clock) -> int:
    rt = IntelligenceRuntime(factory, settings, clock=clock)
    if args.action == "reconcile":
        out(f"reconciled {rt.reconcile()} orphaned investigation(s)")
        return 0
    if not settings.intelligence_enabled:
        out("error: INTELLIGENCE_ENABLED is false; nothing to run")
        return 1
    n = rt.run_pending(limit=args.limit)
    out(f"ran {n} pending investigation(s) ({settings.llm_provider} provider)")
    return 0


def main_entry(args: argparse.Namespace, database_url: str | None, settings: IntelSettings) -> int:
    from dataops_ai.data_plane.db import make_engine, make_session_factory

    if not database_url:
        print("error: DATABASE_URL is not set", file=sys.stderr)
        return 1
    os.environ.pop("PYTHONINSPECT", None)
    return execute(args, make_session_factory(make_engine(database_url)), settings)
