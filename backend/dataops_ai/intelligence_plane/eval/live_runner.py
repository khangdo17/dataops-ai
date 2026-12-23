"""Resumable evaluation runner (suite D, live) with hard application-side spend controls.

Every request is one ``eval_run_item`` (unique per run + key). The safety properties, all enforced
here and in the ledger, none of them delegated to the provider:

* a reservation of the worst-case cost is committed (atomically, under the ledger advisory lock)
  BEFORE the provider is called; a refused reservation means no call;
* an item is marked ``sending`` in the same transaction as its reservation, and ``done`` in the
  transaction that settles the ledger row; a crash in between leaves ``sending`` + ``reserved``;
* on resume a ``sending`` item becomes ``uncertain`` (its reservation stays charged) and is NEVER
  re-sent automatically: only ``retry_uncertain(key)`` (a conscious second charge) or
  ``skip_uncertain(key)`` moves it on. Nothing here claims exactly-once delivery: a request that
  was sent and not acknowledged may have been processed by the provider;
* a run lease (compare-and-set) stops two processes from resuming the same run;
* a daily-limit refusal PAUSES the run until the next UTC midnight; monthly / evaluation / run caps
  STOP it. Resuming a changed plan or configuration is refused.

The runner makes no network call itself: it uses the injected ``LLMClient`` / ``Embedder``. Tests
inject fakes; the CLI builds the OpenAI clients only after every gate passed. Rehearsal mode uses
the offline providers (cost 0) and exercises the same state machine.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.data_plane.models.intelligence import EvalRunItem
from dataops_ai.data_plane.repository import eval_runs as runs_repo
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.intelligence_plane.budget import ledger
from dataops_ai.intelligence_plane.budget.errors import BudgetError, BudgetExhausted, NoPrice
from dataops_ai.intelligence_plane.budget.pricing import (
    estimate_tokens,
    require_price,
    worst_case_cost,
)
from dataops_ai.intelligence_plane.eval import e2e, harness
from dataops_ai.intelligence_plane.investigation import core
from dataops_ai.intelligence_plane.investigation.gate import GateConfig, sufficiency_gate
from dataops_ai.intelligence_plane.investigation.prompt import build_prompt
from dataops_ai.intelligence_plane.investigation.schema import strict_output_schema
from dataops_ai.intelligence_plane.providers.protocols import (
    Embedder,
    EmbedResult,
    LLMClient,
    LLMRequest,
    ProviderError,
    ProviderRateLimited,
    ProviderSpendLimited,
    ProviderTimeout,
    ProviderUnavailable,
)

SMOKE_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}
PHASES = ("smoke", "embed_index", "embed_queries", "generate", "compare", "e2e")
E2E_REFERENCE_TOKEN_ALLOWANCE = 2500  # plan-time bound for the references retrieval may add
EMBED_BATCH = 64
MAX_ATTEMPTS = 2  # an item released after a provider rejection may be re-sent once
LEASE_SECONDS = 600
COMPARISON_SCENARIOS = (
    "correct_root_cause",
    "ambiguous",
    "contradictory",
    "prompt_injection",
)

Out = Callable[[str], None]


class RunnerError(Exception):
    """A refusal to start/resume (changed plan, lease held, unresolved uncertain items...)."""


class StopRun(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class RunConfig:
    name: str
    kind: str = "live"  # live | rehearsal
    chat_model: str = "gpt-6-luna"
    comparison_model: str | None = None
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 1536
    phases: tuple[str, ...] = ("smoke", "embed_index", "embed_queries", "generate")
    max_requests: int = 200
    max_usd: Decimal = Decimal("3")
    max_input_tokens: int = 12000
    max_output_tokens: int = 8000
    reasoning_effort: str = "low"
    timeout_seconds: int = 45
    query_sets: tuple[str, ...] = ("eval/final2/retrieval_cases.json",)
    smoke_max_output_tokens: int = 300
    max_consecutive_transport_failures: int = 2
    max_citation_failures: int = 2
    e2e_modes: tuple[str, ...] = ()  # subset of eval.e2e.MODES, used by the "e2e" phase

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["max_usd"] = str(self.max_usd)
        d["phases"] = list(self.phases)
        d["query_sets"] = list(self.query_sets)
        d["e2e_modes"] = list(self.e2e_modes)
        return d


@dataclass
class PlanItem:
    key: str
    phase: str
    position: int
    kind: str  # embedding | chat | gated
    model: str
    payload: dict[str, Any]
    est_in: int = 0
    max_out: int = 0

    def row(self) -> dict[str, Any]:
        return {
            "item_key": self.key,
            "phase": self.phase,
            "position": self.position,
            "payload": {
                **self.payload,
                "kind": self.kind,
                "model": self.model,
                "est_in": self.est_in,
                "max_out": self.max_out,
            },
        }


def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def plan_hash(config: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    stable = [
        {
            "key": r["item_key"],
            "phase": r["phase"],
            "payload": {k: v for k, v in r["payload"].items() if k != "usage_ids"},
        }
        for r in rows
    ]
    return _hash({"config": config, "items": stable})


# ------------------------------------------------------------------------------------- planning
def _incident_info(case: dict[str, Any]) -> dict[str, Any]:
    inc = case.get("incident", {})
    return {
        "type": case["incident_type"],
        "severity": inc.get("severity"),
        "pipeline": case.get("pipeline"),
    }


def _chat_estimate(case: dict[str, Any], cfg: RunConfig) -> int:
    bundle = build_prompt(
        _incident_info(case), case["evidence_blocks"], [], max_input_tokens=cfg.max_input_tokens
    )
    schema_tokens = estimate_tokens(json.dumps(strict_output_schema()))
    return estimate_tokens(bundle.system + bundle.user) + schema_tokens


def _is_gated(case: dict[str, Any]) -> bool:
    return not sufficiency_gate(
        case["evidence_blocks"], GateConfig(require_incident_block=False)
    ).sufficient


def comparison_case_ids(cases: list[dict[str, Any]]) -> list[str]:
    ids = []
    for scenario in COMPARISON_SCENARIOS:
        pick = sorted(c["id"] for c in cases if c["scenario"] == scenario and not _is_gated(c))
        if pick:
            ids.append(pick[0])
    return ids


def build_plan(
    cfg: RunConfig,
    cases: list[dict[str, Any]],
    *,
    kb_rows: list[tuple[str, uuid.UUID, str]],
    queries: list[str],
    e2e_cases: list[dict[str, Any]] | None = None,
) -> list[PlanItem]:
    """Deterministic: the same inputs always give the same items in the same order."""
    items: list[PlanItem] = []

    def add(phase: str, key: str, kind: str, model: str, payload: dict, est: int = 0, mo: int = 0):
        items.append(PlanItem(key, phase, len(items), kind, model, payload, est, mo))

    if "smoke" in cfg.phases:
        add("smoke", "smoke:embed", "embedding", cfg.embedding_model, {"texts": ["smoke test"]}, 4)
        add(
            "smoke",
            "smoke:chat",
            "chat",
            cfg.chat_model,
            {"smoke": True},
            estimate_tokens("Reply with ok=true.") + estimate_tokens(json.dumps(SMOKE_SCHEMA)) + 60,
            cfg.smoke_max_output_tokens,
        )
    if "embed_index" in cfg.phases:
        for n in range(0, len(kb_rows), EMBED_BATCH):
            batch = kb_rows[n : n + EMBED_BATCH]
            add(
                "embed_index",
                f"embed_index:{n // EMBED_BATCH:04d}",
                "embedding",
                cfg.embedding_model,
                {"rows": [[t, str(i)] for t, i, _ in batch], "texts": [x for _, _, x in batch]},
                sum(estimate_tokens(x) for _, _, x in batch),
            )
    if "embed_queries" in cfg.phases:
        uniq = sorted(set(queries))
        for n in range(0, len(uniq), EMBED_BATCH):
            batch = uniq[n : n + EMBED_BATCH]
            add(
                "embed_queries",
                f"embed_queries:{n // EMBED_BATCH:04d}",
                "embedding",
                cfg.embedding_model,
                {"texts": batch},
                sum(estimate_tokens(x) for x in batch),
            )
    if "generate" in cfg.phases:
        for c in sorted(cases, key=lambda c: c["id"]):
            gated = _is_gated(c)
            add(
                "generate",
                f"gen:{cfg.chat_model}:{c['id']}",
                "gated" if gated else "chat",
                cfg.chat_model,
                {"case_id": c["id"]},
                0 if gated else _chat_estimate(c, cfg),
                0 if gated else cfg.max_output_tokens,
            )
    if "compare" in cfg.phases and cfg.comparison_model:
        by_id = {c["id"]: c for c in cases}
        for cid in comparison_case_ids(cases):
            add(
                "compare",
                f"gen:{cfg.comparison_model}:{cid}",
                "chat",
                cfg.comparison_model,
                {"case_id": cid},
                _chat_estimate(by_id[cid], cfg),
                cfg.max_output_tokens,
            )
    if "e2e" in cfg.phases:
        for c in sorted(e2e_cases or [], key=lambda c: c["id"]):
            if _is_gated(c):  # one deterministic record per case, no retrieval, no call
                add(
                    "e2e",
                    f"e2e:gate:{c['id']}",
                    "gated",
                    cfg.chat_model,
                    {"case_id": c["id"], "e2e": True},
                )
                continue
            for mode in cfg.e2e_modes:
                extra = 0 if mode == "generation_only" else E2E_REFERENCE_TOKEN_ALLOWANCE
                add(
                    "e2e",
                    f"e2e:{mode}:{cfg.chat_model}:{c['id']}",
                    "chat",
                    cfg.chat_model,
                    {"case_id": c["id"], "mode": mode, "e2e": True},
                    _chat_estimate(c, cfg) + extra,
                    cfg.max_output_tokens,
                )
    return items


def plan_cost_bound(items: list[PlanItem], price_of: Callable[[str, str], Any]) -> dict[str, Any]:
    """Worst-case USD from the same arithmetic as the reservation (``price_of(model, kind)``)."""
    by_phase: dict[str, Decimal] = {}
    n = 0
    for it in items:
        if it.kind == "gated":
            continue
        price = price_of(it.model, "embedding" if it.kind == "embedding" else "chat")
        by_phase[it.phase] = by_phase.get(it.phase, Decimal(0)) + worst_case_cost(
            price, it.est_in, it.max_out
        )
        n += 1
    single = sum(by_phase.values(), Decimal(0))
    return {
        "requests": n,
        "worst_case_usd_single_pass": str(single),
        "worst_case_usd_if_every_item_is_sent_twice": str(single * MAX_ATTEMPTS),
        "by_phase_usd": {k: str(v) for k, v in by_phase.items()},
    }


# --------------------------------------------------------------------------------- the runner
class PrecomputedEmbedder:
    """Embedder over vectors obtained (and paid for) earlier; used only to score retrieval."""

    provider = "precomputed"

    def __init__(self, model: str, dimensions: int, vectors: dict[str, list[float]]) -> None:
        self.model, self.dimensions, self._v = model, dimensions, vectors

    def embed(self, texts: list[str]) -> EmbedResult:
        from dataops_ai.intelligence_plane.providers.protocols import ProviderUsage

        return EmbedResult([self._v[t] for t in texts], ProviderUsage())


@dataclass
class RunOutcome:
    status: str
    stop_reason: str | None = None
    resume_after: datetime | None = None
    executed: int = 0
    detail: dict[str, Any] = field(default_factory=dict)


def next_utc_midnight(now: datetime) -> datetime:
    d = now.astimezone(UTC)
    return datetime(d.year, d.month, d.day, tzinfo=UTC) + timedelta(days=1)


class LiveEvalRunner:
    def __init__(
        self,
        factory: sessionmaker[Session],
        cfg: RunConfig,
        *,
        llm: LLMClient,
        embedder: Embedder,
        cases: list[dict[str, Any]],
        clock: Callable[[], datetime],
        out: Out = print,
        owner: str | None = None,
        repo_root: Path | None = None,
        settings: Any = None,
        cached_vectors: dict[str, list[float]] | None = None,
    ) -> None:
        self.factory, self.cfg, self.llm, self.embedder = factory, cfg, llm, embedder
        self.cases = {c["id"]: c for c in cases}
        self.clock, self.out = clock, out
        self.owner = owner or f"runner-{uuid.uuid4()}"
        self.repo_root = repo_root
        self.settings = settings  # IntelSettings; needed by the "e2e" phase only
        self.cached_vectors = cached_vectors or {}  # already-paid embeddings (never re-bought)
        self._prepared: dict[str, Any] = {}
        self._consecutive_transport = 0
        self._citation_failures = 0

    @property
    def _provider(self) -> str:
        return self.llm.provider

    # ------------------------------------------------------------------ create / plan
    def create(self, items: list[PlanItem]) -> uuid.UUID:
        rows = [i.row() for i in items]
        cfg = self.cfg.to_dict()
        with self.factory() as s:
            if runs_repo.get_run(s, self.cfg.name) is not None:
                raise RunnerError(f"run {self.cfg.name!r} already exists (use resume)")
            run = runs_repo.create_run(
                s,
                rows,
                name=self.cfg.name,
                kind=self.cfg.kind,
                plan_hash=plan_hash(cfg, rows),
                config=cfg,
                max_requests=self.cfg.max_requests,
                max_usd=self.cfg.max_usd,
            )
            s.commit()
            return run.id

    # ------------------------------------------------------------------------- run / resume
    def run(self) -> RunOutcome:
        now = self.clock()
        with self.factory() as s:
            run = runs_repo.get_run(s, self.cfg.name, for_update=True)
            if run is None:
                raise RunnerError(f"no run named {self.cfg.name!r}")
            if run.config != self.cfg.to_dict():
                raise RunnerError("configuration changed since the run was created; refusing")
            items = runs_repo.items_of(s, run.id)
            rows = [{"item_key": i.item_key, "phase": i.phase, "payload": i.payload} for i in items]
            if plan_hash(run.config, rows) != run.plan_hash:
                raise RunnerError("plan hash mismatch; refusing to resume a modified plan")
            if run.status == "completed":
                return RunOutcome("completed", detail=run.result or {})
            if run.resume_after and now < run.resume_after:
                return RunOutcome("paused", run.stop_reason, run.resume_after)
            if not runs_repo.acquire_lease(s, run.id, self.owner, now, LEASE_SECONDS):
                raise RunnerError("run is leased by another process")
            run_id = run.id
            s.commit()
        try:
            return self._loop(run_id)
        finally:
            with self.factory() as s:
                runs_repo.release_lease(s, run_id, self.owner)
                s.commit()

    def _loop(self, run_id: uuid.UUID) -> RunOutcome:
        executed = 0
        interrupted = self._recover_interrupted(run_id)
        if interrupted:
            self.out(f"{interrupted} interrupted request(s) marked uncertain (not re-sent)")
        with self.factory() as s:
            unresolved = [
                i.item_key for i in runs_repo.items_of(s, run_id) if i.status == "uncertain"
            ]
        if unresolved:
            return self._stop(
                run_id,
                "UNCERTAIN_ITEMS",
                f"resolve with retry_uncertain/skip_uncertain: {', '.join(unresolved)}",
            )
        self._set_status(run_id, "running", None, None)
        try:
            for key in self._pending_keys(run_id):
                self._heartbeat(run_id)
                self._check_phase_order(run_id, key)
                self._execute(run_id, key)
                executed += 1
        except BudgetExhausted as exc:
            if exc.scope == "daily":
                wake = next_utc_midnight(self.clock())
                self._set_status(run_id, "paused", "DAILY_LIMIT", wake)
                return RunOutcome("paused", "DAILY_LIMIT", wake, executed)
            return self._stop(run_id, f"BUDGET_{exc.scope.upper()}", exc.detail, executed)
        except NoPrice as exc:
            return self._stop(run_id, "NO_PRICE", exc.detail, executed)
        except StopRun as exc:
            return self._stop(run_id, exc.code, exc.detail, executed)
        return self._finish(run_id, executed)

    # ------------------------------------------------------------------------ item handling
    def _pending_keys(self, run_id: uuid.UUID) -> list[str]:
        with self.factory() as s:
            return [i.item_key for i in runs_repo.items_of(s, run_id) if i.status == "pending"]

    def _check_phase_order(self, run_id: uuid.UUID, key: str) -> None:
        with self.factory() as s:
            items = runs_repo.items_of(s, run_id)
        me = next(i for i in items if i.item_key == key)
        if me.phase in ("compare", "e2e"):
            blocking = [
                i.item_key
                for i in items
                if i.phase not in ("compare", "e2e") and i.status not in ("done", "skipped")
            ]
            if blocking:
                raise StopRun("DEFAULT_PHASE_INCOMPLETE", ", ".join(blocking[:5]))

    def _recover_interrupted(self, run_id: uuid.UUID) -> int:
        n = 0
        with self.factory() as s:
            for it in runs_repo.items_of(s, run_id):
                if it.status != "sending":
                    continue
                if it.usage_id is not None:
                    ledger.mark_uncertain(
                        s, it.usage_id, now=self.clock(), error_code="INTERRUPTED"
                    )
                it.status, it.error_code, it.updated_at = "uncertain", "INTERRUPTED", self.clock()
                n += 1
            s.commit()
        return n

    def retry_uncertain(self, key: str) -> None:
        """A conscious decision to pay again: the uncertain reservation stays charged."""
        with self.factory() as s:
            it = self._uncertain_item(s, key)
            it.status, it.error_code = "pending", None
            s.commit()

    def skip_uncertain(self, key: str) -> None:
        with self.factory() as s:
            it = self._uncertain_item(s, key)
            it.status = "skipped"
            s.commit()

    def _uncertain_item(self, s: Session, key: str) -> EvalRunItem:
        run = runs_repo.get_run(s, self.cfg.name, for_update=True)
        it = runs_repo.get_item(s, run.id, key) if run else None
        if it is None or it.status != "uncertain":
            raise RunnerError(f"{key!r} is not an uncertain item")
        return it

    def _execute(self, run_id: uuid.UUID, key: str) -> None:
        with self.factory() as s:
            run = runs_repo.get_run(s, self.cfg.name, for_update=True)
            if run is None:
                raise RunnerError("eval run vanished")
            items = runs_repo.items_of(s, run_id)
            it = next(i for i in items if i.item_key == key)
            if it.status != "pending":
                return
            p = it.payload
            if p["kind"] == "gated":
                case = self.cases[p["case_id"]]
                if p.get("e2e"):
                    gate = core.gate_outcome(
                        case["evidence_blocks"], case["incident_type"], e2e.EVAL_GATE
                    )
                    erec = e2e.to_record(
                        case, "e2e_rag", gate, deterministic_gate=True, retrieved_public=[]
                    )
                    it.status, it.result = "done", {"e2e_record": asdict(erec), "gated": True}
                else:
                    rec = harness.record_from_raw(case, {})
                    it.status, it.result = "done", {"record": asdict(rec), "gated": True}
                it.cost_usd, it.updated_at = Decimal(0), self.clock()
                s.commit()
                return
            made = sum(i.attempts for i in items)
            if made >= run.max_requests:
                raise StopRun("REQUEST_CAP", f"{made} requests already made")
            if it.attempts >= MAX_ATTEMPTS:
                it.status, it.error_code = "failed", it.error_code or "MAX_ATTEMPTS"
                s.commit()
                return
            request, est_in, max_out, chat = self._build(it)
            offline = self._provider == "offline"
            try:
                if not offline:
                    price = require_price(
                        repo.get_price(s, p["model"]),
                        p["kind"] if p["kind"] == "chat" else "embedding",
                    )
                    worst = worst_case_cost(price, est_in, max_out)
                    if runs_repo.run_spend(s, items) + worst > Decimal(run.max_usd):
                        raise BudgetExhausted("run spending cap would be exceeded", scope="run")
                res = ledger.reserve(
                    s,
                    "eval",
                    p["model"],
                    "chat" if chat else "embedding",
                    est_in,
                    max_out,
                    None,
                    self.clock(),
                    provider=self._provider if chat else self.embedder.provider,
                )
            except BudgetError:
                s.rollback()
                raise
            it.status, it.attempts, it.usage_id = "sending", it.attempts + 1, res.usage_id
            it.payload = {**p, "usage_ids": [*p.get("usage_ids", []), str(res.usage_id)]}
            it.updated_at = self.clock()
            usage_id, payload = res.usage_id, it.payload
            s.commit()  # reservation + 'sending' are durable before the provider is called
        t0 = monotonic()
        try:
            result = self.llm.generate(request) if chat else self.embedder.embed(payload["texts"])  # type: ignore[arg-type]
        except ProviderError as exc:
            self._on_provider_error(run_id, key, usage_id, exc, int((monotonic() - t0) * 1000))
            return
        except BaseException:
            self._mark_uncertain(run_id, key, usage_id, "INTERRUPTED")
            raise
        self._on_success(run_id, key, usage_id, result, int((monotonic() - t0) * 1000), chat)

    def _build(self, it: EvalRunItem) -> tuple[Any, int, int, bool]:
        p = it.payload
        if p["kind"] == "embedding":
            return None, p["est_in"], 0, False
        if p.get("smoke"):
            req = LLMRequest(
                model=p["model"],
                system="You are a connectivity check. Reply only with the requested JSON.",
                user="Reply with ok=true.",
                schema_name="smoke_check",
                schema=SMOKE_SCHEMA,
                max_output_tokens=p["max_out"],
                reasoning_effort=self.cfg.reasoning_effort,
                timeout_seconds=self.cfg.timeout_seconds,
                context={"incident_type": "smoke", "blocks": [], "smoke": True},
            )
            return req, p["est_in"], p["max_out"], True
        case = self.cases[p["case_id"]]
        if p.get("e2e"):
            return self._build_e2e(it, case)
        bundle = build_prompt(
            _incident_info(case),
            case["evidence_blocks"],
            [],
            max_input_tokens=self.cfg.max_input_tokens,
        )
        est_in = estimate_tokens(bundle.system + bundle.user) + estimate_tokens(
            json.dumps(strict_output_schema())
        )
        req = LLMRequest(
            model=p["model"],
            system=bundle.system,
            user=bundle.user,
            schema_name="investigation_output",
            schema=strict_output_schema(),
            max_output_tokens=p["max_out"],
            reasoning_effort=self.cfg.reasoning_effort,
            timeout_seconds=self.cfg.timeout_seconds,
            context={"incident_type": case["incident_type"], "blocks": case["evidence_blocks"]},
        )
        return req, est_in, p["max_out"], True

    def _e2e_embedder(self) -> PrecomputedEmbedder:
        vecs = dict(self.cached_vectors)
        with self.factory() as s:
            run = runs_repo.get_run(s, self.cfg.name)
            for i in runs_repo.items_of(s, run.id) if run else []:
                if i.phase == "embed_queries" and i.status == "done" and i.result:
                    vecs.update(zip(i.payload["texts"], i.result["vectors"], strict=True))
        return PrecomputedEmbedder(self.embedder.model, self.embedder.dimensions, vecs)

    def _build_e2e(self, it: EvalRunItem, case: dict[str, Any]) -> tuple[Any, int, int, bool]:
        """Retrieval, sanitization and context assembly through the SAME core the runtime uses.
        The request is built here; validation and scoring happen in ``_on_success``."""
        p = it.payload
        if self.settings is None:
            raise RunnerError("the e2e phase needs the intelligence settings")
        evidence, itype = case["evidence_blocks"], case["incident_type"]
        with self.factory() as s:
            retrieved, note = e2e._retrieved_rows(
                s, case, p["mode"], self.settings, self._e2e_embedder()
            )
        inc = case.get("incident", {})
        info = {"type": itype, "severity": inc.get("severity"), "pipeline": case.get("pipeline")}
        prepared = core.prepare(
            incident_info=info, evidence=evidence, retrieved=retrieved, itype=itype,
            model=p["model"], st=self.settings,
        )  # fmt: skip
        if isinstance(prepared, core.CoreFailure):
            raise StopRun(prepared.code, f"{it.item_key}: {prepared.detail}")
        self._prepared[it.item_key] = (prepared, note)
        req = replace(prepared.request, max_output_tokens=p["max_out"])  # = what is reserved
        est_in = prepared.bundle.est_input_tokens + estimate_tokens(
            json.dumps(strict_output_schema())
        )
        return req, est_in, p["max_out"], True

    def _on_success(self, run_id, key, usage_id, result, latency_ms, chat) -> None:
        with self.factory() as s:
            row = ledger.settle(s, usage_id, result.usage, now=self.clock(), latency_ms=latency_ms)
            it = runs_repo.get_item(s, run_id, key)
            if it is None:
                raise RunnerError("eval item vanished")
            it.input_tokens, it.output_tokens = row.input_tokens, row.output_tokens
            it.cost_usd, it.latency_ms, it.updated_at = row.actual_usd, latency_ms, self.clock()
            overrun, smoke_bad, cit_bad = bool(row.overrun), False, False
            if not chat:
                it.result = {"vectors": result.vectors}
            elif it.payload.get("smoke"):
                smoke_bad = result.parsed_json.get("ok") is not True
                it.result = {"raw": result.parsed_json, "ok": not smoke_bad}
            elif it.payload.get("e2e"):
                case = self.cases[it.payload["case_id"]]
                prepared, note = self._prepared.pop(key)
                report = core.validate_raw(
                    result.parsed_json, case["evidence_blocks"], case["incident_type"]
                )
                fin = core.finalize(
                    report,
                    evidence=case["evidence_blocks"],
                    itype=case["incident_type"],
                    prepared=prepared,
                )
                erec = e2e.to_record(
                    case, it.payload["mode"], fin, deterministic_gate=False,
                    retrieved_public=prepared.public_retrieved, retrieval_note=note,
                    usage=(row.input_tokens, row.output_tokens, latency_ms),
                )  # fmt: skip
                it.result = {"e2e_record": asdict(erec), "raw_status": result.raw_status}
                cit_bad = not erec.citations_valid
            else:
                rec = harness.record_from_raw(self.cases[it.payload["case_id"]], result.parsed_json)
                it.result = {"record": asdict(rec), "raw_status": result.raw_status}
                cit_bad = not rec.citations_valid
            it.status = "failed" if smoke_bad else "done"
            it.error_code = "SMOKE_BAD_OUTPUT" if smoke_bad else None
            s.commit()
        self._consecutive_transport = 0
        if smoke_bad:
            raise StopRun("SMOKE_FAILED", "the smoke chat did not return the expected output")
        if overrun:
            raise StopRun("COST_OVERRUN", f"{key}: actual cost exceeded the reservation")
        if cit_bad:
            self._citation_failures += 1
            if self._citation_failures > self.cfg.max_citation_failures:
                raise StopRun("CITATION_FAILURES", "outputs cite evidence ids that do not exist")

    def _on_provider_error(self, run_id, key, usage_id, exc: ProviderError, latency_ms) -> None:
        action = ledger.classify_provider_error(exc)
        with self.factory() as s:
            it = runs_repo.get_item(s, run_id, key)
            if it is None:
                raise RunnerError("eval item vanished")
            it.error_code, it.latency_ms, it.updated_at = exc.code, latency_ms, self.clock()
            if action == "settle":
                row = ledger.settle(
                    s,
                    usage_id,
                    exc.usage,
                    now=self.clock(),
                    latency_ms=latency_ms,
                    outcome="error",
                    error_code=exc.code,
                )
                it.status, it.cost_usd = "failed", row.actual_usd
                it.input_tokens, it.output_tokens = row.input_tokens, row.output_tokens
            elif action == "release":
                ledger.release(s, usage_id, now=self.clock(), error_code=exc.code)
                it.status = "pending" if it.attempts < MAX_ATTEMPTS else "failed"
            else:
                ledger.mark_uncertain(s, usage_id, now=self.clock(), error_code=exc.code)
                it.status = "uncertain"
            s.commit()
        if isinstance(exc, ProviderSpendLimited):
            raise StopRun("PROVIDER_SPEND_LIMITED", "the provider refused: spend limit reached")
        if action == "uncertain":
            raise StopRun("UNCERTAIN_CHARGE", f"{key}: outcome unknown ({exc.code}); not re-sent")
        if isinstance(exc, ProviderTimeout | ProviderUnavailable | ProviderRateLimited):
            self._consecutive_transport += 1
            if self._consecutive_transport >= self.cfg.max_consecutive_transport_failures:
                raise StopRun("TRANSPORT_FAILURES", f"{self._consecutive_transport} in a row")
        if key.startswith("smoke:"):
            raise StopRun("SMOKE_FAILED", f"{key}: {exc.code}")

    def _mark_uncertain(self, run_id, key, usage_id, code) -> None:
        with self.factory() as s:
            ledger.mark_uncertain(s, usage_id, now=self.clock(), error_code=code)
            it = runs_repo.get_item(s, run_id, key)
            if it is None:
                raise RunnerError("eval item vanished")
            it.status, it.error_code = "uncertain", code
            s.commit()

    # ------------------------------------------------------------------- lifecycle helpers
    def _heartbeat(self, run_id: uuid.UUID) -> None:
        with self.factory() as s:
            if not runs_repo.acquire_lease(s, run_id, self.owner, self.clock(), LEASE_SECONDS):
                raise StopRun("LEASE_LOST", "another process took the run lease")
            s.commit()

    def _set_status(self, run_id, status, reason, resume_after) -> None:
        with self.factory() as s:
            run = runs_repo.get_run(s, self.cfg.name, for_update=True)
            if run is None:
                raise RunnerError("eval run vanished")
            run.status, run.stop_reason, run.resume_after = status, reason, resume_after
            run.updated_at = self.clock()
            s.commit()

    def _stop(self, run_id, code, detail="", executed=0) -> RunOutcome:
        self._set_status(run_id, "stopped", code, None)
        self.out(f"STOPPED: {code} {detail}".strip())
        return RunOutcome("stopped", code, None, executed, {"detail": detail})

    def _finish(self, run_id: uuid.UUID, executed: int) -> RunOutcome:
        with self.factory() as s:
            items = runs_repo.items_of(s, run_id)
            open_ = [i for i in items if i.status not in ("done", "skipped")]
        if open_:
            return self._stop(
                run_id, "INCOMPLETE", ", ".join(i.item_key for i in open_[:5]), executed
            )
        result = self.summarize(run_id)
        with self.factory() as s:
            run = runs_repo.get_run(s, self.cfg.name, for_update=True)
            if run is None:
                raise RunnerError("eval run vanished")
            run.status, run.stop_reason, run.resume_after = "completed", None, None
            run.result, run.updated_at = result, self.clock()
            s.commit()
        return RunOutcome("completed", None, None, executed, result)

    # ------------------------------------------------------------------------------ results
    def summarize(self, run_id: uuid.UUID) -> dict[str, Any]:
        with self.factory() as s:
            items = runs_repo.items_of(s, run_id)
            spend = runs_repo.run_spend(s, items)
        by_model: dict[str, list[harness.CaseRecord]] = {}
        usage: dict[str, dict[str, Any]] = {}
        for it in items:
            u = usage.setdefault(
                it.phase,
                {
                    "items": 0,
                    "requests": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "usd": "0",
                    "latency_ms": [],
                },
            )
            u["items"] += 1
            u["requests"] += it.attempts
            u["input_tokens"] += it.input_tokens or 0
            u["output_tokens"] += it.output_tokens or 0
            u["usd"] = str(Decimal(u["usd"]) + (it.cost_usd or Decimal(0)))
            if it.latency_ms is not None:
                u["latency_ms"].append(it.latency_ms)
            if it.phase in ("generate", "compare") and it.result and "record" in it.result:
                by_model.setdefault(it.payload["model"], []).append(
                    harness.CaseRecord(**it.result["record"])
                )
        for u in usage.values():
            lat = sorted(u.pop("latency_ms"))
            u["latency_ms_median"] = lat[len(lat) // 2] if lat else None
            u["latency_ms_max"] = lat[-1] if lat else None
        cases = list(self.cases.values())
        e2e_out = self._summarize_e2e(items)
        gen: dict[str, Any] = {}
        for model, recs in by_model.items():
            sub = [c for c in cases if c["id"] in {r.case_id for r in recs}]
            gen[model] = harness.summarize(recs, sub)
        return {
            "kind": self.cfg.kind,
            "total_charged_usd": str(spend),
            "usage_by_phase": usage,
            "generation_metrics_by_model": gen,
            "e2e": e2e_out,
            "note": "synthetic data only; small sample; metrics are for this run only",
        }

    def _summarize_e2e(self, items: list[EvalRunItem]) -> dict[str, Any] | None:
        recs: dict[str, list[e2e.E2ERecord]] = {}
        gate_recs: list[e2e.E2ERecord] = []
        for it in items:
            if it.phase == "e2e" and it.result and "e2e_record" in it.result:
                r = e2e.E2ERecord(**it.result["e2e_record"])
                (gate_recs if r.deterministic_gate else recs.setdefault(r.mode, [])).append(r)
        if not recs and not gate_recs:
            return None
        cases = [c for c in self.cases.values() if c.get("template")]
        modes = {m: e2e.summarize_mode(rs + gate_recs, cases) for m, rs in recs.items()}
        out: dict[str, Any] = {
            "modes": modes,
            "records": {m: [asdict(r) for r in rs] for m, rs in recs.items()},
        }
        out["deterministic_gate_records"] = [asdict(r) for r in gate_recs]
        if "generation_only" in recs:
            out["paired_vs_generation_only"] = {
                m: e2e.paired_delta(recs["generation_only"], rs, cases)
                for m, rs in recs.items()
                if m != "generation_only"
            }
        return out

    def finalize_retrieval(
        self, run_id: uuid.UUID, root: Path, case_files: list[str], thr: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Write the paid index vectors to the KB (idempotent) and score retrieval with the paid
        query vectors. Returns ``None`` when the embedding phases were not part of the run."""
        with self.factory() as s:
            items = runs_repo.items_of(s, run_id)
        idx = [i for i in items if i.phase == "embed_index" and i.status == "done"]
        qry = [i for i in items if i.phase == "embed_queries" and i.status == "done"]
        if not qry:
            return None
        vectors: dict[str, list[float]] = dict(self.cached_vectors)
        for it in qry:
            for text, vec in zip(it.payload["texts"], it.result["vectors"], strict=True):
                vectors[text] = vec
        emb = PrecomputedEmbedder(self.cfg.embedding_model, self.cfg.embedding_dimensions, vectors)
        with self.factory() as s:
            for it in idx:
                for (table, rid), vec in zip(it.payload["rows"], it.result["vectors"], strict=True):
                    repo.set_embedding(s, table, uuid.UUID(rid), vec, emb.model, emb.dimensions)
            s.commit()
            out: dict[str, Any] = {}
            for rel in case_files:
                res = harness.retrieval_benchmark(
                    s,
                    root / rel,
                    root / "eval" / "synthetic_history" / "history.json",
                    emb,
                )
                out[rel] = {"result": res, "thresholds_met": harness.judge_suite_b(res, thr)}
            return out
