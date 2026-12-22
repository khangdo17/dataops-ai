"""Hybrid retriever: pgvector cosine + Postgres full-text, fused by reciprocal rank.

Scope filters are applied in SQL (pipeline-scoped docs of another pipeline can never appear;
synthetic history only when ``include_synthetic``). A minimum-score floor drops weak candidates
per method (for full-text the score is the fraction of query terms matched, with its own
``min_coverage`` floor, a strict majority by default), at most ``max_per_doc`` chunks per
document, then top-k and a character budget bound the result. Without a query vector (no
embeddings / embedder unavailable) it degrades to full-text only and says so in ``methods``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from dataops_ai.data_plane.repository import intelligence as repo

RRF_K = 60
DEFAULT_CHAR_BUDGET = 6000
ALL_CORPORA = ("technical_docs", "pipeline_config")


@dataclass(frozen=True)
class Retrieved:
    id: str
    kind: str  # chunk | summary
    source_path: str
    title: str
    breadcrumb: str
    body: str
    corpus: str
    origin: str  # live | synthetic
    scores: dict[str, float]
    content_hash: str | None = None

    def public(self) -> dict[str, Any]:
        """What is persisted/served: ids and scores, no body (the prompt copy is separate)."""
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "source_path": self.source_path,
            "breadcrumb": self.breadcrumb,
            "corpus": self.corpus,
            "origin": self.origin,
            "scores": {k: round(v, 4) for k, v in self.scores.items()},
        }


@dataclass
class RetrievalResult:
    items: list[Retrieved]
    methods: list[str] = field(default_factory=list)
    note: str = ""


def retrieve(
    session: Session,
    query: str,
    *,
    query_vector: list[float] | None = None,
    embedding_model: str | None = None,
    mode: str = "hybrid",
    top_k: int = 6,
    min_score: float = 0.15,
    pipeline_id: uuid.UUID | None = None,
    pipeline_slug: str | None = None,
    corpora: tuple[str, ...] = ALL_CORPORA,
    include_synthetic: bool = False,
    include_real: bool = True,
    char_budget: int = DEFAULT_CHAR_BUDGET,
    pool: int = 30,
    min_coverage: float = 0.6,
    max_per_doc: int = 1,
    incident_type: str | None = None,
) -> RetrievalResult:
    origins = tuple(o for o, on in (("real", include_real), ("synthetic", include_synthetic)) if on)
    want = {"hybrid": ("vector", "fts"), "vector": ("vector",), "fts": ("fts",)}[mode]
    ranked: dict[str, list[dict[str, Any]]] = {}
    used: list[str] = []
    note = ""
    for method in want:
        if method == "vector" and (query_vector is None or embedding_model is None):
            note = (
                "no query embedding: full-text only" if mode == "hybrid" else "no query embedding"
            )
            continue
        cands = repo.search_candidates(
            session,
            mode=method,
            query_vector=query_vector,
            query_text=query,
            embedding_model=embedding_model,
            pipeline_id=pipeline_id,
            pipeline_slug=pipeline_slug,
            corpora=corpora,
            origins=origins,
            limit=pool,
            min_coverage=min_coverage,
        )
        ranked[method] = [c for c in cands if c["score"] >= min_score]
        used.append(method)
    fused: dict[str, dict[str, Any]] = {}
    for method, cands in ranked.items():
        for rank, c in enumerate(cands, 1):
            key = f"{c['kind']}:{c['id']}"
            entry = fused.setdefault(key, {"row": c, "scores": {}, "fused": 0.0})
            entry["scores"][method] = c["score"]
            entry["fused"] += 1.0 / (RRF_K + rank)
    order = sorted(fused.values(), key=lambda e: (-e["fused"], str(e["row"]["id"])))
    items: list[Retrieved] = []
    size = 0
    per_doc: dict[str, int] = {}
    for e in order:
        r = e["row"]
        doc_key = f"{r['kind']}:{r['source_path']}"
        if per_doc.get(doc_key, 0) >= max_per_doc:
            continue  # diversity: the best chunk of a document stands for it
        per_doc[doc_key] = per_doc.get(doc_key, 0) + 1
        if len(items) >= top_k or size + len(r["body"]) > char_budget:
            break
        size += len(r["body"])
        items.append(
            Retrieved(
                str(r["id"]),
                r["kind"],
                r["source_path"],
                r["title"],
                r["breadcrumb"],
                r["body"],
                r["corpus"],
                r["origin"],
                {**e["scores"], "fused": e["fused"]},
                r.get("content_hash"),
            )
        )
    return RetrievalResult(items, used, note)
