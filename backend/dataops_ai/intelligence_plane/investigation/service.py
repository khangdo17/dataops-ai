"""Public entry points of the intelligence plane (consumed by ``api/`` and the CLI).

CP1 contract (signatures are final; behavior is filled in by later checkpoints):

* ``create_investigation(session, incident_id, operator_id, now, model=None, *, settings)``
  -> ``CreateResult(investigation, created, cached)``; flushes, never commits (the caller commits,
  then notifies the runtime). Raises ``IntelligenceDisabled`` / ``IncidentNotFound`` /
  ``InvestigationNotAllowed``; makes no provider call and never changes incident state.
* ``get_investigation(session, investigation_id) -> Investigation | None``
* ``list_investigations(session, incident_id, *, cursor=None, limit=20) -> list[Investigation]``
  (newest first, keyset on ``(created_at, id)``; ask for ``limit + 1`` to detect another page).
* ``intelligence_status(session, settings, now) -> IntelligenceStatus`` (never any key material).
* ``investigation_usage(session, investigation_id) -> UsageTotals``.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, NamedTuple

from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import Investigation
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.data_plane.repository.intelligence import UsageTotals
from dataops_ai.intelligence_plane.budget.admission import limits_for
from dataops_ai.intelligence_plane.budget.errors import NoPrice
from dataops_ai.intelligence_plane.budget.ledger import day_window, month_window
from dataops_ai.intelligence_plane.budget.pricing import require_price
from dataops_ai.intelligence_plane.evidence.builder import build_evidence
from dataops_ai.intelligence_plane.investigation.prompt import PROMPT_VERSION
from dataops_ai.intelligence_plane.investigation.schema import SCHEMA_VERSION
from dataops_ai.intelligence_plane.providers.offline import OFFLINE_MODEL
from dataops_ai.intelligence_plane.providers.openai_client import api_key_present
from dataops_ai.intelligence_plane.settings import IntelSettings


class IntelligenceError(Exception):
    code = "INTELLIGENCE_ERROR"


class IntelligenceDisabled(IntelligenceError):
    code = "INTELLIGENCE_DISABLED"


class IncidentNotFound(IntelligenceError):
    code = "INCIDENT_NOT_FOUND"


class InvestigationNotAllowed(IntelligenceError):
    """The plane cannot run right now; ``reasons`` are stable codes (no provider call made)."""

    code = "INVESTIGATION_NOT_ALLOWED"

    def __init__(self, reasons: list[str], detail: str = "") -> None:
        super().__init__(detail or ", ".join(reasons))
        self.reasons = reasons
        self.detail = detail or ", ".join(reasons)


class CreateResult(NamedTuple):
    investigation: Investigation
    created: bool
    cached: bool


@dataclass(frozen=True)
class IntelligenceStatus:
    enabled: bool
    provider: str
    live_enabled: bool
    live_ready: bool
    reasons: list[str]
    models: dict[str, str]
    prices_as_of: str | None
    budgets: dict[str, Decimal]
    spent: dict[str, Decimal]
    remaining: dict[str, Decimal]
    uncertain_usd: Decimal
    workers: int
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def can_investigate(self) -> bool:
        """Button gate: plane enabled and (offline provider, or every live gate met)."""
        return bool(self.extra.get("can_investigate"))

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "provider": self.provider,
            "live_enabled": self.live_enabled,
            "live_ready": self.live_ready,
            "reasons": list(self.reasons),
            "models": dict(self.models),
            "prices_as_of": self.prices_as_of,
            "budgets": {k: float(v) for k, v in self.budgets.items()},
            "spent": {k: float(v) for k, v in self.spent.items()},
            "remaining": {k: float(v) for k, v in self.remaining.items()},
            "uncertain_usd": float(self.uncertain_usd),
            "workers": self.workers,
        }


def get_investigation(session: Session, investigation_id: uuid.UUID) -> Investigation | None:
    return repo.get_investigation(session, investigation_id)


def list_investigations(
    session: Session,
    incident_id: uuid.UUID,
    *,
    cursor: tuple[datetime, uuid.UUID] | None = None,
    limit: int = 20,
) -> list[Investigation]:
    return repo.list_investigations(session, incident_id, cursor=cursor, limit=limit)


def investigation_usage(session: Session, investigation_id: uuid.UUID) -> UsageTotals:
    return repo.investigation_usage(session, investigation_id)


def _model_for(settings: IntelSettings, model: str | None) -> str:
    if model in (None, "default"):
        return settings.llm_model_investigation
    if model == "alt":
        if not settings.llm_model_investigation_alt:
            raise InvestigationNotAllowed(["ALT_MODEL_NOT_CONFIGURED"])
        return settings.llm_model_investigation_alt
    raise InvestigationNotAllowed(["UNKNOWN_MODEL"], "model must be 'default' or 'alt'")


def cache_key_for(
    dedup_key: str, snapshot_hash: str, corpus_version: str, provider: str, model: str
) -> str:
    """sha256(incident dedup key, evidence snapshot hash, corpus version, provider+model, prompt
    version, schema version). A completed row with this key short-circuits any new request; the
    one-completed-per-cache-key partial unique index is the arbiter, not this function."""
    raw = "\x1f".join(
        [
            dedup_key,
            snapshot_hash,
            corpus_version,
            f"{provider}:{model}",
            PROMPT_VERSION,
            SCHEMA_VERSION,
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def create_investigation(
    session: Session,
    incident_id: uuid.UUID,
    operator_id: uuid.UUID | None,
    now: datetime,
    model: str | None = None,
    *,
    settings: IntelSettings,
) -> CreateResult:
    """Request an investigation (operator-triggered only). Flushes; the caller commits, then
    notifies the runtime. Never calls a provider and never touches incident state.

    * plane disabled -> ``IntelligenceDisabled``; unknown incident -> ``IncidentNotFound``
    * an active (pending|running) row is returned as ``created=False, cached=False``
    * live provider with an unmet gate -> ``InvestigationNotAllowed(reasons)``
    * a completed row with the same cache key is returned as ``cached=True`` (no new row)
    * otherwise a ``pending`` row is inserted; concurrent operators are arbitrated by the
      ``ux_investigation_one_active_per_incident`` partial unique index (loser gets the winner)
    """
    if not settings.intelligence_enabled:
        raise IntelligenceDisabled("the intelligence plane is disabled")
    incident = repo.get_incident_row(session, incident_id)
    if incident is None:
        raise IncidentNotFound(str(incident_id))
    chosen = _model_for(settings, model)
    active = repo.active_investigation(session, incident_id)
    if active is not None:
        return CreateResult(active, False, False)
    offline = settings.llm_provider == "offline"
    if not offline:
        blockers = live_blockers(session, settings, now)
        if blockers:
            raise InvestigationNotAllowed(blockers)
    provider = "offline" if offline else "openai"
    model_label = OFFLINE_MODEL if offline else chosen
    evidence = build_evidence(session, incident, max_blocks=settings.evidence_max_blocks)
    corpus = repo.corpus_version(session)
    key = cache_key_for(incident.dedup_key, evidence.snapshot_hash, corpus, provider, model_label)
    cached = repo.completed_by_cache_key(session, key)
    if cached is not None:
        return CreateResult(cached, False, True)
    row = repo.insert_pending(
        session,
        incident_id=incident.id,
        pipeline_id=incident.pipeline_id,
        is_simulated=incident.is_simulated,
        requested_by=operator_id,
        provider=provider,
        model=model_label,
        prompt_version=PROMPT_VERSION,
        schema_version=SCHEMA_VERSION,
        corpus_version=corpus,
        evidence_snapshot_hash=evidence.snapshot_hash,
        cache_key=key,
        evidence=evidence.blocks,
        retrieved=[],
        created_at=now,
    )
    if row is None:  # lost the race to another operator's request
        winner = repo.active_investigation(session, incident_id)
        if winner is None:  # finished in between: fall back to the cache/insert path once
            winner = repo.completed_by_cache_key(session, key)
            if winner is not None:
                return CreateResult(winner, False, True)
            raise InvestigationNotAllowed(["CONCURRENT_REQUEST"], "retry the request")
        return CreateResult(winner, False, False)
    return CreateResult(row, True, False)


def live_blockers(session: Session, settings: IntelSettings, now: datetime) -> list[str]:
    """Stable codes of every unmet live-path gate (empty = a live call could be admitted).
    Reads only: never calls a provider. Mirrors the checks ``reserve`` enforces at call time."""
    reasons: list[str] = []
    if settings.llm_provider != "openai" or not settings.llm_live_enabled:
        reasons.append("LIVE_DISABLED")
    if settings.llm_provider == "openai" and not api_key_present():
        reasons.append("NO_API_KEY")  # reported independently of the live flag; presence only
    try:
        require_price(repo.get_price(session, settings.llm_model_investigation), "chat")
    except NoPrice:
        reasons.append("NO_PRICE")
    setting = repo.get_setting(session)
    d0, d1 = day_window(now)
    m0, m1 = month_window(now)
    if (
        setting is None
        or setting.daily_budget_usd <= 0
        or setting.monthly_budget_usd <= 0
        or repo.spend_between(session, d0, d1) >= setting.daily_budget_usd
        or repo.spend_between(session, m0, m1) >= setting.monthly_budget_usd
    ):
        reasons.append("BUDGET_EXHAUSTED")
    lim = limits_for(setting, offline=False)
    if min(lim.concurrent, lim.per_minute, lim.per_hour, lim.per_incident_per_hour) <= 0:
        reasons.append("ADMISSION_REJECTED")
    return reasons


def intelligence_status(
    session: Session, settings: IntelSettings, now: datetime
) -> IntelligenceStatus:
    """Plane status for the API/UI. Fail-closed reasons; never any key material."""
    setting = repo.get_setting(session)
    d0, d1 = day_window(now)
    m0, m1 = month_window(now)
    zero = Decimal(0)
    budgets = {
        "daily": Decimal(setting.daily_budget_usd) if setting else zero,
        "monthly": Decimal(setting.monthly_budget_usd) if setting else zero,
        "eval": Decimal(setting.eval_budget_usd) if setting else zero,
    }
    spent = {
        "day": repo.spend_between(session, d0, d1),
        "month": repo.spend_between(session, m0, m1),
    }
    remaining = {
        "day": max(zero, budgets["daily"] - spent["day"]),
        "month": max(zero, budgets["monthly"] - spent["month"]),
    }
    price = repo.get_price(session, settings.llm_model_investigation)
    blockers = live_blockers(session, settings, now)
    reasons = (["INTELLIGENCE_DISABLED"] if not settings.intelligence_enabled else []) + blockers
    return IntelligenceStatus(
        enabled=settings.intelligence_enabled,
        provider=settings.llm_provider,
        live_enabled=settings.llm_live_enabled,
        live_ready=settings.intelligence_enabled and not blockers,
        reasons=reasons,
        models={
            "investigation": settings.llm_model_investigation,
            "alt": settings.llm_model_investigation_alt,
            "embedding": settings.llm_model_embedding,
        },
        prices_as_of=str(price.as_of) if price else None,
        budgets=budgets,
        spent=spent,
        remaining=remaining,
        uncertain_usd=repo.uncertain_total(session),
        workers=settings.intel_workers,
        extra={
            "can_investigate": settings.intelligence_enabled
            and (settings.llm_provider == "offline" or not blockers)
        },
    )
