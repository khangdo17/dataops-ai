# ruff: noqa: E501, S608
"""Persistence for the Phase 4 intelligence tables (sole SQL issuer for them).

Read helpers are consumed by the API (through the plane's public functions); write helpers by the
plane. The partial unique indexes and triggers of migrations 0006/0007 are the arbiters of
concurrency; this module only issues SQL and translates their violations.

pgvector note: the extension lives in one schema (not necessarily on ``search_path``), so every
vector cast / operator is schema-qualified with :func:`vector_schema`.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import (
    Incident,
    Investigation,
    LlmModelPrice,
    LlmSetting,
    LlmUsage,
)
from dataops_ai.data_plane.models.intelligence import ACTIVE_STATUSES

_VECTOR_SCHEMA_SQL = text(
    "select n.nspname from pg_extension e join pg_namespace n on n.oid = e.extnamespace "
    "where e.extname = 'vector'"
)


def vector_schema(session: Session) -> str:
    """Schema that holds the pgvector extension ('' if it is not installed)."""
    return session.execute(_VECTOR_SCHEMA_SQL).scalar() or ""


def vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(v):.8g}" for v in values) + "]"


# --------------------------------------------------------------------------- investigations
def get_investigation(
    session: Session, investigation_id: uuid.UUID, *, for_update: bool = False
) -> Investigation | None:
    stmt = select(Investigation).where(Investigation.id == investigation_id)
    if for_update:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def list_investigations(
    session: Session,
    incident_id: uuid.UUID,
    *,
    cursor: tuple[datetime, uuid.UUID] | None = None,
    limit: int = 20,
) -> list[Investigation]:
    """Newest first (``created_at DESC, id DESC``); ``cursor`` = (created_at, id) of the last
    row seen. Callers wanting a next-page flag ask for ``limit + 1``."""
    stmt = select(Investigation).where(Investigation.incident_id == incident_id)
    if cursor is not None:
        stmt = stmt.where(
            (Investigation.created_at < cursor[0])
            | ((Investigation.created_at == cursor[0]) & (Investigation.id < cursor[1]))
        )
    stmt = stmt.order_by(Investigation.created_at.desc(), Investigation.id.desc()).limit(limit)
    return list(session.execute(stmt).scalars())


def active_investigation(session: Session, incident_id: uuid.UUID) -> Investigation | None:
    return session.execute(
        select(Investigation).where(
            Investigation.incident_id == incident_id, Investigation.status.in_(ACTIVE_STATUSES)
        )
    ).scalar_one_or_none()


def completed_by_cache_key(session: Session, cache_key: str) -> Investigation | None:
    return session.execute(
        select(Investigation).where(
            Investigation.cache_key == cache_key,
            Investigation.status == "completed",
            Investigation.outcome.in_(("hypotheses", "insufficient_evidence")),
        )
    ).scalar_one_or_none()


def get_incident_row(session: Session, incident_id: uuid.UUID) -> Incident | None:
    return session.get(Incident, incident_id)


def insert_pending(session: Session, **values: Any) -> Investigation | None:
    """Insert a ``pending`` row; ``None`` when another active row won the one-active-per-incident
    partial unique index (the caller then returns that active row)."""
    row = Investigation(status="pending", trigger="manual", **values)
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError as exc:
        if "ux_investigation_one_active_per_incident" in str(exc.orig):
            return None
        raise
    return row


def claim_next_pending(
    session: Session, *, now: datetime, lease_seconds: int, incident_id: uuid.UUID | None = None
) -> Investigation | None:
    """Claim the oldest ``pending`` row (``FOR UPDATE SKIP LOCKED``) and lease it."""
    stmt = select(Investigation).where(Investigation.status == "pending")
    if incident_id is not None:
        stmt = stmt.where(Investigation.incident_id == incident_id)
    row = session.execute(
        stmt.order_by(Investigation.created_at, Investigation.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if row is None:
        return None
    row.status = "running"
    row.started_at = now
    row.heartbeat_at = now
    row.lease_expires_at = now + _seconds(lease_seconds)
    row.attempt_count += 1
    session.flush()
    return row


def heartbeat(
    session: Session, investigation_id: uuid.UUID, *, now: datetime, lease_seconds: int
) -> bool:
    res = session.execute(
        update(Investigation)
        .where(Investigation.id == investigation_id, Investigation.status == "running")
        .values(heartbeat_at=now, lease_expires_at=now + _seconds(lease_seconds))
    )
    return res.rowcount == 1


def expired_running(session: Session, *, now: datetime) -> list[Investigation]:
    return list(
        session.execute(
            select(Investigation)
            .where(Investigation.status == "running", Investigation.lease_expires_at < now)
            .with_for_update(skip_locked=True)
        ).scalars()
    )


def _seconds(n: int):
    from datetime import timedelta

    return timedelta(seconds=n)


# --------------------------------------------------------------------------- ledger / settings
def get_setting(session: Session) -> LlmSetting | None:
    return session.get(LlmSetting, 1)


def get_price(session: Session, model: str) -> LlmModelPrice | None:
    return session.get(LlmModelPrice, model)


def list_prices(session: Session) -> list[LlmModelPrice]:
    return list(session.execute(select(LlmModelPrice).order_by(LlmModelPrice.model)).scalars())


@dataclass(frozen=True)
class UsageTotals:
    tokens_in: int
    tokens_cached: int
    tokens_out: int
    tokens_reasoning: int
    cost_usd: Decimal
    calls: int


def investigation_usage(session: Session, investigation_id: uuid.UUID) -> UsageTotals:
    row = session.execute(
        select(
            func.coalesce(func.sum(LlmUsage.input_tokens), 0),
            func.coalesce(func.sum(LlmUsage.cached_input_tokens), 0),
            func.coalesce(func.sum(LlmUsage.output_tokens), 0),
            func.coalesce(func.sum(LlmUsage.reasoning_tokens), 0),
            func.coalesce(func.sum(func.coalesce(LlmUsage.actual_usd, LlmUsage.reserved_usd)), 0),
            func.count(),
        ).where(
            LlmUsage.investigation_id == investigation_id,
            LlmUsage.status.in_(("reserved", "settled", "uncertain")),
        )
    ).one()
    return UsageTotals(
        int(row[0]), int(row[1]), int(row[2]), int(row[3]), Decimal(row[4]), int(row[5])
    )


def spend_between(
    session: Session, start: datetime, end: datetime, *, purpose: str | None = None
) -> Decimal:
    """Charged amount of reserved|settled|uncertain rows created in [start, end)."""
    stmt = select(
        func.coalesce(func.sum(func.coalesce(LlmUsage.actual_usd, LlmUsage.reserved_usd)), 0)
    ).where(
        LlmUsage.created_at >= start,
        LlmUsage.created_at < end,
        LlmUsage.status.in_(("reserved", "settled", "uncertain")),
    )
    if purpose:
        stmt = stmt.where(LlmUsage.purpose == purpose)
    return Decimal(session.execute(stmt).scalar_one())


def uncertain_total(session: Session) -> Decimal:
    return Decimal(
        session.execute(
            select(func.coalesce(func.sum(LlmUsage.reserved_usd), 0)).where(
                LlmUsage.status == "uncertain"
            )
        ).scalar_one()
    )


def is_integrity_error(exc: IntegrityError, name: str) -> bool:
    return name in str(exc.orig)


# --------------------------------------------------------------------------- budget primitives
_BUDGET_LOCK = "dataops_ai.llm_budget"


def lock_budget(session: Session) -> None:
    """Transaction-scoped advisory lock serializing every reservation (safe behind a pooler)."""
    session.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": _BUDGET_LOCK})


def count_running(session: Session) -> int:
    return int(
        session.execute(
            select(func.count()).select_from(Investigation).where(Investigation.status == "running")
        ).scalar_one()
    )


def count_started_since(
    session: Session, since: datetime, *, incident_id: uuid.UUID | None = None
) -> int:
    stmt = select(func.count()).select_from(Investigation).where(Investigation.started_at >= since)
    if incident_id is not None:
        stmt = stmt.where(Investigation.incident_id == incident_id)
    return int(session.execute(stmt).scalar_one())


def investigation_incident_id(session: Session, investigation_id: uuid.UUID) -> uuid.UUID | None:
    return session.execute(
        select(Investigation.incident_id).where(Investigation.id == investigation_id)
    ).scalar_one_or_none()


def get_usage(
    session: Session, usage_id: uuid.UUID, *, for_update: bool = False
) -> LlmUsage | None:
    stmt = select(LlmUsage).where(LlmUsage.id == usage_id)
    if for_update:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def list_usage(session: Session, *, status: str | None = None, limit: int = 50) -> list[LlmUsage]:
    stmt = select(LlmUsage)
    if status:
        stmt = stmt.where(LlmUsage.status == status)
    return list(session.execute(stmt.order_by(LlmUsage.created_at.desc()).limit(limit)).scalars())


def reserved_usage_for(session: Session, investigation_id: uuid.UUID) -> list[LlmUsage]:
    return list(
        session.execute(
            select(LlmUsage)
            .where(LlmUsage.investigation_id == investigation_id, LlmUsage.status == "reserved")
            .with_for_update()
        ).scalars()
    )


# --------------------------------------------------------------------------- knowledge base
def get_document(session: Session, corpus: str, source_path: str):
    from dataops_ai.data_plane.models import KnowledgeBaseDocument

    return session.execute(
        select(KnowledgeBaseDocument).where(
            KnowledgeBaseDocument.corpus == corpus, KnowledgeBaseDocument.source_path == source_path
        )
    ).scalar_one_or_none()


def chunks_of(session: Session, document_id: uuid.UUID):
    from dataops_ai.data_plane.models import KnowledgeBaseChunk

    return list(
        session.execute(
            select(KnowledgeBaseChunk)
            .where(KnowledgeBaseChunk.document_id == document_id)
            .order_by(KnowledgeBaseChunk.chunk_index)
        ).scalars()
    )


def set_embedding(
    session: Session,
    table: str,
    row_id: uuid.UUID,
    vector: Sequence[float],
    model: str,
    dimensions: int,
) -> None:
    if table not in ("knowledge_base_chunk", "incident_resolution_summary"):
        raise ValueError(table)
    vs = vector_schema(session)
    session.execute(
        text(
            f'UPDATE {table} SET embedding = CAST(:v AS "{vs}".vector), '  # noqa: S608
            "embedding_model = :m, embedding_dimensions = :d WHERE id = :i"
        ),
        {"v": vector_literal(vector), "m": model, "d": dimensions, "i": row_id},
    )


def clear_embedding(session: Session, table: str, row_id: uuid.UUID) -> None:
    if table not in ("knowledge_base_chunk", "incident_resolution_summary"):
        raise ValueError(table)
    session.execute(
        text(
            f"UPDATE {table} SET embedding = NULL, embedding_model = NULL, "
            "embedding_dimensions = NULL WHERE id = :i"
        ),
        {"i": row_id},
    )


def rows_needing_embedding(
    session: Session, model: str, dimensions: int
) -> list[tuple[str, uuid.UUID, str]]:
    """(table, id, text) of chunks/summaries with no embedding or one from another model."""
    out: list[tuple[str, uuid.UUID, str]] = []
    for table, expr in (
        ("knowledge_base_chunk", "heading_breadcrumb || E'\\n' || chunk_text"),
        (
            "incident_resolution_summary",
            "incident_type || E'\\n' || symptom_summary || E'\\n' || root_cause_summary "
            "|| E'\\n' || resolution_summary",
        ),
    ):
        rows = session.execute(
            text(
                f"SELECT id, {expr} FROM {table} WHERE embedding IS NULL "  # noqa: S608
                "OR embedding_model IS DISTINCT FROM :m OR embedding_dimensions IS DISTINCT FROM :d "
                "ORDER BY created_at, id"
            ),
            {"m": model, "d": dimensions},
        ).all()
        out.extend((table, r[0], r[1]) for r in rows)
    return out


def corpus_version(session: Session) -> str:
    """sha256 over (document path + content hash + ordered chunk hashes) of every indexed
    document, sorted by (corpus, source_path). Stable while the indexed content is unchanged."""
    import hashlib

    rows = session.execute(
        text(
            "SELECT d.corpus, d.source_path, d.content_hash, "
            "coalesce(string_agg(c.chunk_hash, ',' ORDER BY c.chunk_index), '') "
            "FROM knowledge_base_document d LEFT JOIN knowledge_base_chunk c ON c.document_id = d.id "
            "GROUP BY d.id ORDER BY d.corpus, d.source_path"
        )
    ).all()
    h = hashlib.sha256()
    for r in rows:
        h.update("|".join(r).encode() + b"\n")
    return h.hexdigest()


def kb_counts(session: Session) -> dict[str, int]:
    q = lambda sql: int(session.execute(text(sql)).scalar_one())  # noqa: E731
    return {
        "documents": q("select count(*) from knowledge_base_document"),
        "chunks": q("select count(*) from knowledge_base_chunk"),
        "chunks_embedded": q(
            "select count(*) from knowledge_base_chunk where embedding is not null"
        ),
        "summaries_real": q("select count(*) from incident_resolution_summary where origin='real'"),
        "summaries_synthetic": q(
            "select count(*) from incident_resolution_summary where origin='synthetic'"
        ),
        "summaries_embedded": q(
            "select count(*) from incident_resolution_summary where embedding is not null"
        ),
    }


_CAND_COLS = (
    "c.id AS id, 'chunk' AS kind, d.source_path AS source_path, d.title AS title, "
    "c.heading_breadcrumb AS breadcrumb, c.chunk_text AS body, d.corpus AS corpus, "
    "'live' AS origin"
)
_SUM_COLS = (
    "s.id AS id, 'summary' AS kind, ('summary:' || s.origin) AS source_path, "
    "(s.incident_type || ' (' || s.pipeline_slug || ')') AS title, "
    "'incident resolution summary' AS breadcrumb, "
    "(s.symptom_summary || E'\\nRoot cause: ' || s.root_cause_summary || E'\\nResolution: ' "
    "|| s.resolution_summary) AS body, 'incident_history' AS corpus, "
    "CASE WHEN s.origin = 'real' THEN 'live' ELSE 'synthetic' END AS origin, s.content_hash AS content_hash, "
    "s.incident_type AS item_type"
)


def chunks_by_source(session: Session, source_path: str, limit: int = 1) -> list[dict[str, Any]]:
    """The first chunk(s) of one knowledge-base document, in the candidate row shape (used by the
    oracle-context evaluation to supply the gold reference exactly as retrieval would)."""
    rows = session.execute(
        text(
            f"SELECT {_CAND_COLS} FROM knowledge_base_chunk c "  # noqa: S608
            "JOIN knowledge_base_document d ON d.id = c.document_id "
            "WHERE d.source_path = :p ORDER BY c.chunk_index LIMIT :n"
        ),
        {"p": source_path, "n": limit},
    )
    return [dict(r._mapping) for r in rows]


def search_candidates(
    session: Session,
    *,
    mode: str,
    query_vector: Sequence[float] | None,
    query_text: str,
    embedding_model: str | None,
    pipeline_id: uuid.UUID | None,
    pipeline_slug: str | None,
    corpora: Sequence[str],
    origins: Sequence[str],
    limit: int,
    min_coverage: float = 0.6,
) -> list[dict[str, Any]]:
    """Candidates of one ranking method (``vector`` cosine | ``fts`` ts_rank_cd), best first, each
    with a raw ``score`` in [0, 1]. Filters are applied in SQL (pipeline scope, corpus, origin);
    the caller applies the score floor."""
    vs = vector_schema(session)
    out: list[dict[str, Any]] = []
    doc_scope = "(d.pipeline_id IS NULL OR d.pipeline_id = :pid)"
    sum_scope = "(s.pipeline_slug = :slug)"
    params: dict[str, Any] = {
        "pid": pipeline_id,
        "slug": pipeline_slug,
        "lim": limit,
        "corp": list(corpora),
        "orig": list(origins),
    }
    include_docs = bool(corpora)
    if mode == "vector":
        if query_vector is None or not vs:
            return []
        params.update(q=vector_literal(query_vector), m=embedding_model)
        dist = f'(c.embedding OPERATOR("{vs}".<=>) CAST(:q AS "{vs}".vector))'
        sdist = f'(s.embedding OPERATOR("{vs}".<=>) CAST(:q AS "{vs}".vector))'
        if include_docs:
            out += [
                dict(r._mapping)
                for r in session.execute(
                    text(
                        f"SELECT {_CAND_COLS}, (1 - {dist}) AS score FROM knowledge_base_chunk c "  # noqa: S608
                        "JOIN knowledge_base_document d ON d.id = c.document_id "
                        f"WHERE c.embedding IS NOT NULL AND c.embedding_model = :m AND {doc_scope} "
                        f"AND d.corpus = ANY(:corp) ORDER BY {dist} LIMIT :lim"
                    ),
                    params,
                )
            ]
        if "real" in origins or "synthetic" in origins:
            out += [
                dict(r._mapping)
                for r in session.execute(
                    text(
                        f"SELECT {_SUM_COLS}, (1 - {sdist}) AS score FROM incident_resolution_summary s "  # noqa: S608
                        f"WHERE s.embedding IS NOT NULL AND s.embedding_model = :m AND {sum_scope} "
                        f"AND s.origin = ANY(:orig) ORDER BY {sdist} LIMIT :lim"
                    ),
                    params,
                )
            ]
    elif mode == "fts":
        lexemes = _query_lexemes(session, query_text)
        if not lexemes:
            return []
        n = len(lexemes)
        params.update(
            lex=lexemes,
            tsq=" | ".join(f"'{w}'" for w in lexemes),
            mincov=min_coverage,
            minhit=min(2, n),
        )

        def cov(alias: str) -> str:
            return (
                f"(SELECT count(*) FROM unnest(CAST(:lex AS text[])) AS l(w) "
                f"WHERE {alias}.tsv @@ to_tsquery('simple', quote_literal(l.w)))"
            )

        # score = fraction of the query's (stemmed, stop-word-free) terms the text contains;
        # a text must contain >= min_coverage of them and at least two (or all, if fewer).
        # ts_rank_cd only breaks ties among equal coverage.
        if include_docs:
            out += [
                dict(r._mapping)
                for r in session.execute(
                    text(
                        f"SELECT {_CAND_COLS}, (m.hits::float / {n}) AS score FROM knowledge_base_chunk c "  # noqa: S608
                        "JOIN knowledge_base_document d ON d.id = c.document_id "
                        f"CROSS JOIN LATERAL (SELECT {cov('c')} AS hits) m "
                        f"WHERE m.hits >= :minhit AND m.hits::float / {n} >= :mincov "
                        f"AND {doc_scope} AND d.corpus = ANY(:corp) "
                        "ORDER BY score DESC, ts_rank_cd(c.tsv, to_tsquery('simple', :tsq), 32) DESC, c.id "
                        "LIMIT :lim"
                    ),
                    params,
                )
            ]
        if "real" in origins or "synthetic" in origins:
            out += [
                dict(r._mapping)
                for r in session.execute(
                    text(
                        f"SELECT {_SUM_COLS}, (m.hits::float / {n}) AS score FROM incident_resolution_summary s "  # noqa: S608
                        f"CROSS JOIN LATERAL (SELECT {cov('s')} AS hits) m "
                        f"WHERE m.hits >= :minhit AND m.hits::float / {n} >= :mincov "
                        f"AND {sum_scope} AND s.origin = ANY(:orig) "
                        "ORDER BY score DESC, ts_rank_cd(s.tsv, to_tsquery('simple', :tsq), 32) DESC, s.id "
                        "LIMIT :lim"
                    ),
                    params,
                )
            ]
    else:
        raise ValueError(mode)
    for r in out:
        r["score"] = float(r["score"])
    out.sort(key=lambda r: (-r["score"], str(r["id"])))
    return out[:limit]


def term_document_frequencies(
    session: Session, lexemes: Sequence[str]
) -> tuple[int, dict[str, int]]:
    """(number of indexed texts, {lexeme: number of texts containing it}) over knowledge-base chunks and
    incident summaries, using the same full-text configuration as the stored ``tsv`` columns. Used by
    the retriever's query-informativeness gate (a term found in most texts carries no signal)."""
    n = int(
        session.execute(
            text(
                "SELECT (SELECT count(*) FROM knowledge_base_chunk) + (SELECT count(*) FROM incident_resolution_summary)"
            )
        ).scalar_one()
    )
    df: dict[str, int] = {}
    for w in lexemes:
        df[w] = int(
            session.execute(
                text(
                    "SELECT (SELECT count(*) FROM knowledge_base_chunk c WHERE c.tsv @@ to_tsquery('simple', quote_literal(:w))) "
                    "+ (SELECT count(*) FROM incident_resolution_summary s WHERE s.tsv @@ to_tsquery('simple', quote_literal(:w)))"
                ),
                {"w": w},
            ).scalar_one()
        )
    return n, df


def query_lexemes(session: Session, query_text: str) -> list[str]:
    return _query_lexemes(session, query_text)


def _query_lexemes(session: Session, query_text: str) -> list[str]:
    """Stemmed, stop-word-free distinct terms of the query, using the same 'english' configuration
    that built the stored ``tsv`` columns."""
    row = session.execute(
        text("SELECT tsvector_to_array(to_tsvector('english', :q))"), {"q": query_text[:2000]}
    ).scalar_one()
    return [w for w in (row or []) if len(w) >= 2 and w.isalnum() and w.isascii()][:40]
