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
    item_type: str | None = None  # incident type of a summary / runbook (metadata for boosting)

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


def _doc_key(c: dict[str, Any]) -> str:
    """The unit of diversity. Chunks of one document share a key; every incident-history summary is
    its own unit (all summaries share one ``summary:<origin>`` source path, so keying on the path
    would let only ONE summary through the one-per-document rule: the Phase 4 live evaluation
    found 15 of 20 missed documents were history summaries)."""
    if c["kind"] == "summary":
        return f"summary:{c['id']}"
    return f"{c['kind']}:{c['source_path']}"


def _item_type(row: dict[str, Any]) -> str | None:
    if row.get("item_type"):
        return str(row["item_type"])
    path = str(row.get("source_path", ""))
    if path.startswith("knowledge/runbooks/") and path.endswith(".md"):
        return path.rsplit("/", 1)[-1][:-3]  # runbooks are named after the incident type they cover
    return None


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
    min_informative_terms: int = 2,
    generic_df_ratio: float = 0.5,
    vector_rel_cut: float = 0.5,
    type_boost: float = 1.5,
    vector_weight: float = 1.0,
    fts_weight: float = 1.0,
    vector_min_score: float | None = None,
    corroborate_below: float = 0.0,
    min_history_slots: int = 0,
    history_same_type_only: bool = False,
    fusion: str = "rrf",
    max_history_slots: int | None = None,
) -> RetrievalResult:
    """Hybrid retrieval. Optional mechanisms (all off by default, so default behaviour is the
    Phase 4.1 behaviour): ``vector_min_score`` (an absolute vector floor calibrated per embedder,
    overriding ``min_score`` for the vector method only), ``corroborate_below`` (a vector hit
    scoring below this needs full-text support for the same document; strong semantic hits stand
    alone, so valid paraphrases are not suppressed), ``min_history_slots`` (reserve slots for
    incident-history summaries), ``max_history_slots`` (cap them so summaries cannot crowd out
    runbooks), ``history_same_type_only`` (metadata filter) and ``fusion`` (``rrf`` | ``score``)."""
    if min_informative_terms > 0:
        # Abstention gate: a query with fewer than N *informative* terms (in the corpus, but not in
        # more than ``generic_df_ratio`` of its texts) cannot be matched reliably: return nothing.
        lex = repo.query_lexemes(session, query)
        n_texts, df = repo.term_document_frequencies(session, lex)
        informative = [w for w, c in df.items() if 0 < c <= max(1, generic_df_ratio * n_texts)]
        if len(informative) < min_informative_terms:
            return RetrievalResult(
                [], [], f"QUERY_TOO_GENERIC: {len(informative)} informative term(s)"
            )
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
        floor = (
            vector_min_score if (method == "vector" and vector_min_score is not None) else min_score
        )
        kept = [c for c in cands if c["score"] >= floor]
        if history_same_type_only and incident_type:
            kept = [
                c for c in kept if c["kind"] != "summary" or c.get("item_type") == incident_type
            ]
        ranked[method] = kept
        used.append(method)
    if corroborate_below > 0 and "vector" in ranked and "fts" in ranked:
        fts_docs = {_doc_key(c) for c in ranked["fts"]}
        ranked["vector"] = [
            c
            for c in ranked["vector"]
            if c["score"] >= corroborate_below or _doc_key(c) in fts_docs
        ]
    if vector_rel_cut > 0 and ranked.get("vector"):
        best = ranked["vector"][0][
            "score"
        ]  # relative cut: drop candidates far weaker than the best
        ranked["vector"] = [c for c in ranked["vector"] if c["score"] >= vector_rel_cut * best]
    fused: dict[str, dict[str, Any]] = {}
    for method, cands in ranked.items():
        for rank, c in enumerate(cands, 1):
            key = f"{c['kind']}:{c['id']}"
            entry = fused.setdefault(key, {"row": c, "scores": {}, "fused": 0.0})
            entry["scores"][method] = c["score"]
            w = vector_weight if method == "vector" else fts_weight
            entry["fused"] += w * (c["score"] if fusion == "score" else 1.0 / (RRF_K + rank))
    if incident_type and type_boost != 1.0:
        for e in fused.values():
            if _item_type(e["row"]) == incident_type:
                e["fused"] *= (
                    type_boost  # metadata-aware: same-incident-type runbooks/history first
                )
    order = sorted(fused.values(), key=lambda e: (-e["fused"], str(e["row"]["id"])))
    items: list[Retrieved] = []
    size = 0
    per_doc: dict[str, int] = {}
    for e in order:
        r = e["row"]
        doc_key = _doc_key(r)
        if per_doc.get(doc_key, 0) >= max_per_doc:
            continue  # diversity: the best chunk of a document stands for it
        if (
            max_history_slots is not None
            and r["kind"] == "summary"
            and sum(1 for i in items if i.kind == "summary") >= max_history_slots
        ):
            continue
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
                _item_type(r),
            )
        )
    if min_history_slots > 0:
        items = _reserve_history(items, order, min_history_slots, top_k, char_budget)
    return RetrievalResult(items, used, note)


def _reserve_history(
    items: list[Retrieved], order: list[dict[str, Any]], slots: int, top_k: int, char_budget: int
) -> list[Retrieved]:
    """Guarantee up to ``slots`` incident-history summaries (when any candidate exists) by
    replacing the weakest non-summary items, keeping the rest of the ranking intact."""
    have = sum(1 for i in items if i.kind == "summary")
    if have >= slots:
        return items
    chosen = {i.id for i in items}
    extra = [
        e for e in order if e["row"]["kind"] == "summary" and str(e["row"]["id"]) not in chosen
    ]
    out = list(items)
    for e in extra[: slots - have]:
        r = e["row"]
        victim = next((n for n in range(len(out) - 1, -1, -1) if out[n].kind != "summary"), None)
        if victim is None and len(out) >= top_k:
            break
        new = Retrieved(
            str(r["id"]), r["kind"], r["source_path"], r["title"], r["breadcrumb"], r["body"],
            r["corpus"], r["origin"], {**e["scores"], "fused": e["fused"]},
            r.get("content_hash"), _item_type(r),
        )  # fmt: skip
        if victim is not None and len(out) >= top_k:
            del out[victim]
        out.append(new)
    return out[:top_k]
