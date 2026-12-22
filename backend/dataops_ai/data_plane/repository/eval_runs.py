"""Persistence for resumable evaluation runs (``eval_run`` / ``eval_run_item``). SQL lives here."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models.intelligence import EvalRun, EvalRunItem, LlmUsage


def get_run(session: Session, name: str, *, for_update: bool = False) -> EvalRun | None:
    stmt = select(EvalRun).where(EvalRun.name == name)
    if for_update:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def list_runs(session: Session) -> list[EvalRun]:
    return list(session.execute(select(EvalRun).order_by(EvalRun.created_at)).scalars())


def create_run(session: Session, items: list[dict[str, Any]], **values: Any) -> EvalRun:
    run = EvalRun(**values)
    session.add(run)
    session.flush()
    for it in items:
        session.add(EvalRunItem(run_id=run.id, **it))
    session.flush()
    return run


def items_of(session: Session, run_id: uuid.UUID) -> list[EvalRunItem]:
    return list(
        session.execute(
            select(EvalRunItem).where(EvalRunItem.run_id == run_id).order_by(EvalRunItem.position)
        ).scalars()
    )


def get_item(session: Session, run_id: uuid.UUID, key: str) -> EvalRunItem | None:
    return session.execute(
        select(EvalRunItem).where(EvalRunItem.run_id == run_id, EvalRunItem.item_key == key)
    ).scalar_one_or_none()


def acquire_lease(
    session: Session, run_id: uuid.UUID, owner: str, now: datetime, ttl_seconds: int
) -> bool:
    """Atomic compare-and-set: succeeds only when the lease is free or expired (or ours)."""
    res = session.execute(
        update(EvalRun)
        .where(
            EvalRun.id == run_id,
            (EvalRun.lease_owner.is_(None))
            | (EvalRun.lease_owner == owner)
            | (EvalRun.lease_expires_at < now),
        )
        .values(lease_owner=owner, lease_expires_at=now + timedelta(seconds=ttl_seconds))
    )
    return res.rowcount == 1  # type: ignore[attr-defined]


def release_lease(session: Session, run_id: uuid.UUID, owner: str) -> None:
    session.execute(
        update(EvalRun)
        .where(EvalRun.id == run_id, EvalRun.lease_owner == owner)
        .values(lease_owner=None, lease_expires_at=None)
    )


def usage_ids_of(items: list[EvalRunItem]) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    for it in items:
        ids.extend(uuid.UUID(x) for x in (it.payload or {}).get("usage_ids", []))
    return ids


def run_spend(session: Session, items: list[EvalRunItem]) -> Decimal:
    """Charged amount of every ledger row this run created (reserved, settled or uncertain)."""
    ids = usage_ids_of(items)
    if not ids:
        return Decimal(0)
    return Decimal(
        session.execute(
            select(
                func.coalesce(
                    func.sum(func.coalesce(LlmUsage.actual_usd, LlmUsage.reserved_usd)), 0
                )
            ).where(LlmUsage.id.in_(ids), LlmUsage.status.in_(("reserved", "settled", "uncertain")))
        ).scalar_one()
    )
