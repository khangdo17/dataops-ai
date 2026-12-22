"""Budget ledger: reserve worst-case cost atomically, settle from usage, reconcile uncertainty.

``reserve`` runs inside one short transaction holding ``pg_advisory_xact_lock`` so concurrent
threads/processes can never over-commit a budget; the caller commits the reservation *before*
calling the provider. A request whose outcome is unknown stays charged at its reserved amount as
``uncertain`` until ``reconcile`` (audited via ``outcome``). No exactly-once claim: the guarantees
are the advisory lock + the ``llm_usage`` guard trigger, and an un-recorded provider charge after a
crash is accounted for conservatively (the reservation is kept, never released automatically).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import LlmUsage
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.intelligence_plane.budget.admission import check_admission
from dataops_ai.intelligence_plane.budget.errors import BudgetError, BudgetExhausted, NoPrice
from dataops_ai.intelligence_plane.budget.pricing import (
    Price,
    actual_cost,
    require_price,
    worst_case_cost,
)
from dataops_ai.intelligence_plane.providers.protocols import ProviderUsage

OFFLINE = "offline"


@dataclass(frozen=True)
class Reservation:
    usage_id: uuid.UUID
    reserved_usd: Decimal
    provider: str
    model: str


def day_window(now: datetime) -> tuple[datetime, datetime]:
    n = now.astimezone(UTC)
    start = n.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def month_window(now: datetime) -> tuple[datetime, datetime]:
    n = now.astimezone(UTC)
    start = n.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start, nxt


def reserve(
    session: Session,
    purpose: str,
    model: str,
    kind: str,
    est_in: int,
    max_out: int,
    investigation_id: uuid.UUID | None,
    now: datetime,
    *,
    provider: str = "openai",
) -> Reservation:
    """Insert a ``reserved`` row or raise ``NoPrice`` / ``BudgetExhausted`` / ``AdmissionRejected``.
    Does NOT commit."""
    repo.lock_budget(session)
    offline = provider == OFFLINE
    setting = repo.get_setting(session)
    if not offline and setting is None:
        raise BudgetExhausted("no llm_setting row (fail closed)")
    if investigation_id is not None and kind == "chat":
        check_admission(session, investigation_id, now, offline=offline, setting=setting)

    if offline:
        row = LlmUsage(
            investigation_id=investigation_id,
            purpose=purpose,
            kind=kind,
            provider=OFFLINE,
            model=model,
            status="reserved",
            reserved_usd=Decimal(0),
            price_snapshot={"offline": True},
            created_at=now,
        )
        session.add(row)
        session.flush()
        return Reservation(row.id, Decimal(0), OFFLINE, model)

    price = require_price(repo.get_price(session, model), kind)
    daily, monthly = Decimal(setting.daily_budget_usd), Decimal(setting.monthly_budget_usd)
    if daily <= 0 or monthly <= 0:
        raise BudgetExhausted("daily/monthly budget is not configured (0)")
    worst = worst_case_cost(price, est_in, max_out)
    d0, d1 = day_window(now)
    m0, m1 = month_window(now)
    if repo.spend_between(session, d0, d1) + worst > daily:
        raise BudgetExhausted("daily budget would be exceeded", scope="daily")
    if repo.spend_between(session, m0, m1) + worst > monthly:
        raise BudgetExhausted("monthly budget would be exceeded", scope="monthly")
    if purpose == "eval":
        eval_cap = Decimal(setting.eval_budget_usd)
        epoch = datetime(2000, 1, 1, tzinfo=UTC)
        if eval_cap <= 0:
            raise BudgetExhausted("eval budget is not configured (0)")
        if (
            repo.spend_between(session, epoch, now + timedelta(days=1), purpose="eval") + worst
            > eval_cap
        ):
            raise BudgetExhausted("eval budget would be exceeded", scope="eval")
    row = LlmUsage(
        investigation_id=investigation_id,
        purpose=purpose,
        kind=kind,
        provider="openai",
        model=model,
        status="reserved",
        reserved_usd=worst,
        price_snapshot={
            **price.snapshot(),
            "est_input_tokens": est_in,
            "max_output_tokens": max_out,
        },
        created_at=now,
    )
    session.add(row)
    session.flush()
    return Reservation(row.id, worst, "openai", model)


def _locked(session: Session, usage_id: uuid.UUID) -> LlmUsage:
    row = repo.get_usage(session, usage_id, for_update=True)
    if row is None:
        raise BudgetError(f"unknown llm_usage {usage_id}")
    return row


def settle(
    session: Session,
    usage_id: uuid.UUID,
    usage: ProviderUsage | None,
    *,
    now: datetime,
    latency_ms: int | None = None,
    outcome: str = "ok",
    error_code: str | None = None,
) -> LlmUsage:
    """reserved -> settled with the cost computed from the provider-reported usage and the price
    snapshot taken at reservation time. ``overrun`` is set when actual > reserved."""
    row = _locked(session, usage_id)
    if row.status != "reserved":
        raise BudgetError(f"cannot settle a {row.status} usage row")
    u = usage or ProviderUsage()
    if row.provider == OFFLINE:
        cost = Decimal(0)
    else:
        cost = actual_cost(
            Price.from_snapshot(row.price_snapshot),
            u.input_tokens,
            u.cached_input_tokens,
            u.output_tokens,
        )
    row.input_tokens, row.cached_input_tokens = u.input_tokens, u.cached_input_tokens
    row.output_tokens, row.reasoning_tokens = u.output_tokens, u.reasoning_tokens
    row.actual_usd = cost
    row.overrun = cost > Decimal(row.reserved_usd)
    row.latency_ms, row.outcome, row.error_code = latency_ms, outcome, error_code
    row.status, row.settled_at = "settled", now
    session.flush()
    return row


def mark_uncertain(
    session: Session,
    usage_id: uuid.UUID,
    *,
    now: datetime,
    error_code: str,
    outcome: str = "unknown",
) -> LlmUsage:
    """Outcome unknown (timeout after send, crash): stays charged at the reserved amount."""
    row = _locked(session, usage_id)
    if row.status != "reserved":
        return row
    row.status, row.outcome, row.error_code, row.settled_at = "uncertain", outcome, error_code, now
    session.flush()
    return row


def release(
    session: Session,
    usage_id: uuid.UUID,
    *,
    now: datetime,
    error_code: str,
    outcome: str = "released",
) -> LlmUsage:
    """The request provably never reached processing (refused locally / rejected up front)."""
    row = _locked(session, usage_id)
    if row.status != "reserved":
        return row
    row.status, row.outcome, row.error_code, row.settled_at = "released", outcome, error_code, now
    session.flush()
    return row


def reconcile(
    session: Session, usage_id: uuid.UUID, actual_usd: Decimal, *, now: datetime, actor: str
) -> LlmUsage:
    """The only way out of ``uncertain``: an operator supplies the real cost. Audited in
    ``outcome``; the guard trigger makes the settled amount final."""
    row = _locked(session, usage_id)
    if row.status != "uncertain":
        raise BudgetError(f"only uncertain rows can be reconciled (this one is {row.status})")
    if actual_usd < 0:
        raise BudgetError("actual_usd must be >= 0")
    row.actual_usd = Decimal(actual_usd)
    row.overrun = Decimal(actual_usd) > Decimal(row.reserved_usd)
    row.status, row.settled_at = "settled", now
    row.outcome = f"reconciled_by:{actor}"[:200]
    session.flush()
    return row


def orphan_investigation_usage(
    session: Session, investigation_id: uuid.UUID, *, now: datetime
) -> int:
    """Lease expired / crash: reserved rows of the run become ``uncertain`` (offline: released,
    it cost nothing). Returns the number of rows changed."""
    n = 0
    for row in repo.reserved_usage_for(session, investigation_id):
        if row.provider == OFFLINE:
            row.status, row.outcome, row.error_code = "released", "orphaned", "ORPHANED"
        else:
            row.status, row.outcome, row.error_code = "uncertain", "orphaned", "ORPHANED"
        row.settled_at = now
        n += 1
    session.flush()
    return n


def classify_provider_error(exc) -> str:
    """Which ledger transition a typed provider error maps to: settle | release | uncertain."""
    if getattr(exc, "usage", None) is not None:
        return "settle"
    if getattr(exc, "rejected_before_processing", False):
        return "release"
    return "uncertain"


__all__ = [
    "NoPrice",
    "Reservation",
    "classify_provider_error",
    "day_window",
    "mark_uncertain",
    "month_window",
    "orphan_investigation_usage",
    "reconcile",
    "release",
    "reserve",
    "settle",
]
