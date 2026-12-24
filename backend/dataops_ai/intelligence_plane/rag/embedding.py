"""Ledgered embedding calls (indexing and query embedding share the LLM budget ledger)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from sqlalchemy.orm import Session

from dataops_ai.intelligence_plane.budget import ledger
from dataops_ai.intelligence_plane.budget.pricing import estimate_tokens
from dataops_ai.intelligence_plane.providers.protocols import Embedder, EmbedResult, ProviderError


def embed_texts(
    session: Session,
    embedder: Embedder,
    texts: list[str],
    *,
    purpose: str,
    now: Callable[[], datetime],
    investigation_id: uuid.UUID | None = None,
) -> EmbedResult:
    """Reserve (committed before the call) -> embed -> settle. Provider errors map to the ledger
    transition of ``classify_provider_error`` and are re-raised. Raises budget errors on refusal."""
    est = sum(estimate_tokens(t) for t in texts)
    res = ledger.reserve(
        session,
        purpose,
        embedder.model,
        "embedding",
        est,
        0,
        investigation_id,
        now(),
        provider=embedder.provider,
    )
    session.commit()
    try:
        out = embedder.embed(texts)
    except ProviderError as exc:
        action = ledger.classify_provider_error(exc)
        if action == "settle":
            ledger.settle(
                session, res.usage_id, exc.usage, now=now(), outcome="error", error_code=exc.code
            )
        elif action == "release":
            ledger.release(session, res.usage_id, now=now(), error_code=exc.code)
        else:
            ledger.mark_uncertain(session, res.usage_id, now=now(), error_code=exc.code)
        session.commit()
        raise
    except BaseException:
        ledger.mark_uncertain(session, res.usage_id, now=now(), error_code="INTERRUPTED")
        session.commit()
        raise
    ledger.settle(session, res.usage_id, out.usage, now=now())
    session.commit()
    return out
