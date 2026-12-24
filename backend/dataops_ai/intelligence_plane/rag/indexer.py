"""Idempotent knowledge-base indexer.

Document ``content_hash`` and per-chunk ``(chunk_hash, embedding_model, dimensions)`` decide what is
re-chunked / re-embedded; a second run over unchanged sources embeds nothing and writes no ledger
rows. Sources are repo files only (``knowledge/**/*.md``, ``docs/REPOSITORY_ANALYSIS.md``,
``docs/adr/0002-metadata-integration.md``) plus per-pipeline config rendered from the registry
(never a credential reference). Every text is sanitized before chunk storage and embedding.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import (
    IncidentResolutionSummary,
    KnowledgeBaseChunk,
    KnowledgeBaseDocument,
)
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.data_plane.repository import registry as registry_repo
from dataops_ai.intelligence_plane.evidence.sanitizer import sanitize
from dataops_ai.intelligence_plane.providers.protocols import Embedder
from dataops_ai.intelligence_plane.rag.chunker import chunk_markdown, content_hash
from dataops_ai.intelligence_plane.rag.embedding import embed_texts

EXTRA_DOCS = ("docs/REPOSITORY_ANALYSIS.md", "docs/adr/0002-metadata-integration.md")
BATCH = 64
MAX_CHUNK_CHARS = 4000


@dataclass(frozen=True)
class SourceDoc:
    corpus: str
    source_type: str
    source_path: str
    title: str
    content: str
    pipeline_slug: str | None = None


@dataclass
class IndexReport:
    documents_seen: int = 0
    documents_changed: int = 0
    chunks_written: int = 0
    chunks_embedded: int = 0
    summaries_added: int = 0
    notes: list[str] = field(default_factory=list)


def _title_of(markdown: str, fallback: str) -> str:
    for line in markdown.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def collect_repo_sources(repo_root: Path, pipeline_slugs: set[str]) -> list[SourceDoc]:
    out: list[SourceDoc] = []
    kdir = repo_root / "knowledge"
    for path in sorted(kdir.rglob("*.md")) if kdir.is_dir() else []:
        rel = path.relative_to(repo_root).as_posix()
        if path.name == "README.md":
            continue  # corpus index for humans, not diagnostic content
        text = path.read_text(encoding="utf-8")
        slug = (
            path.stem if path.parent.name == "pipelines" and path.stem in pipeline_slugs else None
        )
        stype = (
            "runbook"
            if "/runbooks/" in rel
            else "pipeline_profile"
            if "/pipelines/" in rel
            else "known_limitations"
            if "limitation" in path.name
            else "knowledge"
        )
        out.append(SourceDoc("technical_docs", stype, rel, _title_of(text, path.stem), text, slug))
    for rel in EXTRA_DOCS:
        p = repo_root / rel
        if p.is_file():
            text = p.read_text(encoding="utf-8")
            out.append(
                SourceDoc("technical_docs", "design_doc", rel, _title_of(text, p.stem), text)
            )
    return out


def render_pipeline_configs(session: Session) -> list[SourceDoc]:
    """Corpus C: one document per real pipeline from the registry. Deliberately omits the
    Supabase project ref and any credential reference."""
    docs: list[SourceDoc] = []
    for p in registry_repo.list_pipelines(session):
        sources = registry_repo.list_sources(session, p.id)
        lines = [
            f"# Pipeline configuration: {p.slug}",
            "",
            f"## {p.display_name}",
            f"- slug: {p.slug}",
            f"- declared schedule: {p.declared_schedule} "
            f"(every {p.declared_schedule_interval_seconds}s)",
            f"- job timeout: {p.job_timeout_seconds}s",
            f"- freshness threshold: {p.freshness_threshold_seconds}s",
            f"- run id correlator available: {p.has_run_id_correlator}",
            f"- connector-unavailable threshold: {p.connector_unavailable_threshold} failed polls",
            "",
            "## Sources",
            *[
                f"- {s.key} ({s.display_name}){' optional' if s.is_optional else ''}"
                for s in sources
            ],
        ]
        docs.append(
            SourceDoc(
                "pipeline_config",
                "registry_config",
                f"registry:{p.slug}",
                f"Pipeline configuration: {p.slug}",
                "\n".join(lines),
                p.slug,
            )
        )
    return docs


def index_sources(
    session: Session,
    sources: list[SourceDoc],
    embedder: Embedder | None,
    *,
    now: Callable[[], datetime],
    target_tokens: int = 220,
    overlap_tokens: int = 30,
) -> IndexReport:
    rep = IndexReport()
    pipe_ids = {p.slug: p.id for p in registry_repo.list_pipelines(session, include_simulated=True)}
    for src in sources:
        rep.documents_seen += 1
        clean = sanitize(src.content, len(src.content) + 1000)  # redact, no length cap
        chash = content_hash(clean)
        doc = repo.get_document(session, src.corpus, src.source_path)
        existing = repo.chunks_of(session, doc.id) if doc else []
        if doc is not None and doc.content_hash == chash and existing:
            continue  # unchanged: nothing to re-chunk
        rep.documents_changed += 1
        if doc is None:
            doc = KnowledgeBaseDocument(
                corpus=src.corpus,
                source_type=src.source_type,
                source_path=src.source_path,
                title=src.title,
                content_hash=chash,
                last_refreshed_at=now(),
                pipeline_id=pipe_ids.get(src.pipeline_slug) if src.pipeline_slug else None,
            )
            session.add(doc)
            session.flush()
        else:
            doc.content_hash, doc.title, doc.last_refreshed_at = chash, src.title, now()
        new = chunk_markdown(
            clean, title=src.title, target_tokens=target_tokens, overlap_tokens=overlap_tokens
        )
        by_index = {c.chunk_index: c for c in existing}
        for ch in new:
            row = by_index.pop(ch.index, None)
            text = ch.text[:MAX_CHUNK_CHARS]
            if row is None:
                session.add(
                    KnowledgeBaseChunk(
                        document_id=doc.id,
                        chunk_index=ch.index,
                        heading_breadcrumb=ch.breadcrumb,
                        chunk_text=text,
                        chunk_hash=ch.chunk_hash,
                        token_count=ch.token_count,
                    )
                )
                rep.chunks_written += 1
            elif row.chunk_hash != ch.chunk_hash:
                row.heading_breadcrumb, row.chunk_text = ch.breadcrumb, text
                row.chunk_hash, row.token_count = ch.chunk_hash, ch.token_count
                session.flush()
                repo.clear_embedding(session, "knowledge_base_chunk", row.id)
                session.refresh(row)
                rep.chunks_written += 1
        for stale in by_index.values():
            session.delete(stale)
        session.flush()
    session.commit()
    if embedder is not None:
        rep.chunks_embedded = embed_missing(session, embedder, now=now)
    return rep


def embed_missing(
    session: Session,
    embedder: Embedder,
    *,
    now: Callable[[], datetime],
    purpose: str = "embedding_index",
) -> int:
    """Embed only rows lacking an embedding from this model/dimension (cost via the ledger)."""
    todo = repo.rows_needing_embedding(session, embedder.model, embedder.dimensions)
    done = 0
    for i in range(0, len(todo), BATCH):
        batch = todo[i : i + BATCH]
        res = embed_texts(session, embedder, [t for _, _, t in batch], purpose=purpose, now=now)
        for (table, rid, _), vec in zip(batch, res.vectors, strict=True):
            repo.set_embedding(session, table, rid, vec, embedder.model, embedder.dimensions)
        session.commit()
        done += len(batch)
    return done


# ------------------------------------------------------------------------- synthetic history
def summary_hash(item: dict) -> str:
    key = "\n".join(
        str(item.get(k, ""))
        for k in (
            "pipeline_slug",
            "incident_type",
            "symptom_summary",
            "root_cause_summary",
            "resolution_summary",
        )
    )
    return hashlib.sha256(key.encode()).hexdigest()


def load_synthetic_history(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [d for d in data if d.get("origin", "synthetic") == "synthetic"]


def index_synthetic(
    session: Session, items: list[dict], embedder: Embedder | None, *, now: Callable[[], datetime]
) -> IndexReport:
    """Insert labelled synthetic history (origin='synthetic', never linked to an incident)."""
    rep = IndexReport()
    for it in items:
        h = summary_hash(it)
        exists = (
            session.query(IncidentResolutionSummary.id)
            .filter_by(origin="synthetic", content_hash=h)
            .first()
        )
        if exists:
            continue
        session.add(
            IncidentResolutionSummary(
                origin="synthetic",
                incident_id=None,
                pipeline_slug=it["pipeline_slug"],
                incident_type=it["incident_type"],
                symptom_summary=sanitize(it["symptom_summary"]),
                root_cause_summary=sanitize(it["root_cause_summary"]),
                resolution_summary=sanitize(it["resolution_summary"]),
                content_hash=h,
            )
        )
        rep.summaries_added += 1
    session.commit()
    if embedder is not None:
        rep.chunks_embedded = embed_missing(session, embedder, now=now)
    return rep
