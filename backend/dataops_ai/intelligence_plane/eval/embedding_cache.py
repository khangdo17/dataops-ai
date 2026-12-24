"""Reuse of already-paid embeddings: no provider call, no ledger row, nothing paid twice.

The cache is a local file (never committed) written from a finished live run: the exact text that
was embedded for each knowledge-base row, and for each query, with its vector. Applying it to a
scratch database sets the vectors of every knowledge-base row whose current embedding text is in
the cache; rows whose text changed since (a documentation edit) are reported as misses and keep no
vector for that model, so they simply cannot be retrieved by the vector method until embedded.
A query text that is not in the cache raises ``CacheMiss`` rather than silently embedding it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.intelligence_plane.providers.protocols import EmbedResult, ProviderUsage


class CacheMiss(Exception):
    def __init__(self, texts: list[str]) -> None:
        super().__init__(f"{len(texts)} text(s) are not in the embedding cache")
        self.texts = texts


@dataclass
class EmbeddingCache:
    model: str
    dimensions: int
    vectors: dict[str, list[float]]

    @classmethod
    def load(cls, path: Path) -> EmbeddingCache:
        d = json.loads(path.read_text(encoding="utf-8"))
        vecs = {r["text"]: r["vector"] for r in d["kb_rows"]}
        vecs.update(d["query_vectors"])
        return cls(d["model"], int(d["dims"]), vecs)


class CachedEmbedder:
    """Embedder over a cache; unknown text is an error, never a paid request."""

    provider = "cache"

    def __init__(self, cache: EmbeddingCache) -> None:
        self.model, self.dimensions, self._v = cache.model, cache.dimensions, cache.vectors

    def missing(self, texts: list[str]) -> list[str]:
        return [t for t in texts if t not in self._v]

    def embed(self, texts: list[str]) -> EmbedResult:
        miss = self.missing(texts)
        if miss:
            raise CacheMiss(miss)
        return EmbedResult([self._v[t] for t in texts], ProviderUsage())


def holds_paid_evidence(session: Session) -> bool:
    """True when this database has paid-provider usage rows (a real evaluation's ledger)."""
    have = session.execute(text("select to_regclass('public.llm_usage') is not null")).scalar_one()
    if not have:
        return False
    n = session.execute(
        text("select count(*) from public.llm_usage where provider <> 'offline'")
    ).scalar_one()
    return bool(n)


def apply_to_kb(session: Session, cache: EmbeddingCache) -> dict[str, int]:
    """Set cached vectors on every knowledge-base row that has them. Returns hits and misses."""
    todo = repo.rows_needing_embedding(session, cache.model, cache.dimensions)
    hit = miss = 0
    for table, rid, body in todo:
        vec = cache.vectors.get(body)
        if vec is None:
            miss += 1
            continue
        repo.set_embedding(session, table, rid, vec, cache.model, cache.dimensions)
        hit += 1
    session.commit()
    return {"rows": len(todo), "applied": hit, "missing": miss}
