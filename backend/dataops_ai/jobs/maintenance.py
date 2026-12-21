"""Maintenance jobs over Phase 1 tables only. Idempotent: re-running deletes nothing new."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.data_plane.models import RefreshToken

EXPIRED_GRACE = timedelta(days=1)


def purge_expired_refresh_tokens(
    session_factory: sessionmaker[Session], now: datetime | None = None
) -> dict[str, int]:
    cutoff = (now or datetime.now(UTC)) - EXPIRED_GRACE
    with session_factory() as session, session.begin():
        doomed = select(RefreshToken.id).where(RefreshToken.expires_at < cutoff)
        # Detach surviving children first so the self-referencing FK cannot block the delete.
        session.execute(
            update(RefreshToken)
            .where(RefreshToken.rotated_from_id.in_(doomed))
            .values(rotated_from_id=None)
        )
        result = session.execute(delete(RefreshToken).where(RefreshToken.expires_at < cutoff))
    return {"deleted": result.rowcount or 0}
