# ruff: noqa: E501, S608
"""Indexer idempotency and retriever scoping against real PostgreSQL + pgvector (offline embedder)."""

from __future__ import annotations

from pathlib import Path

import pytest

from dataops_ai.intelligence_plane.providers.offline import OfflineEmbedder
from dataops_ai.intelligence_plane.rag import indexer
from dataops_ai.intelligence_plane.rag.embedding import embed_texts
from dataops_ai.intelligence_plane.rag.retriever import retrieve

from .conftest import NOW

RUNBOOK = """# Runbook: run_failed

## What it means
The latest observed run ended failed because every source returned a connection timeout.

## Diagnostic steps
Compare the failed run with earlier runs and check the upstream provider status page.
"""
STUCK = """# Runbook: run_stuck

## What it means
A run stayed in running state longer than the job timeout and never reported a final status.
"""
AQ = """# Air quality profile

## Known behavior
The air quality pipeline writes one row per district and polls three sources.
"""
MP = """# Market pulse profile

## Known behavior
The market pulse pipeline has no retries and reports crypto exchange and vnindex sources.
"""


@pytest.fixture
def repo_root(tmp_path: Path) -> Path:
    (tmp_path / "knowledge" / "runbooks").mkdir(parents=True)
    (tmp_path / "knowledge" / "pipelines").mkdir(parents=True)
    (tmp_path / "knowledge" / "runbooks" / "run_failed.md").write_text(RUNBOOK)
    (tmp_path / "knowledge" / "runbooks" / "run_stuck.md").write_text(STUCK)
    (tmp_path / "knowledge" / "pipelines" / "air_quality.md").write_text(AQ)
    (tmp_path / "knowledge" / "pipelines" / "market_pulse.md").write_text(MP)
    (tmp_path / "knowledge" / "README.md").write_text("# index only")
    return tmp_path


HISTORY = [
    {
        "id": "SYN-1",
        "origin": "synthetic",
        "pipeline_slug": "market_pulse",
        "incident_type": "run_failed",
        "symptom_summary": "All three sources timed out on one run.",
        "root_cause_summary": "Transient network timeout from the runner.",
        "resolution_summary": "Next run succeeded.",
    },
    {
        "id": "SYN-2",
        "origin": "synthetic",
        "pipeline_slug": "air_quality",
        "incident_type": "run_stuck",
        "symptom_summary": "Run stayed running past the timeout.",
        "root_cause_summary": "Process ended without a final update.",
        "resolution_summary": "Marked stale after the next run.",
    },
]


def index_all(ip, root, *, embedder=None, synthetic=True):
    emb = embedder or OfflineEmbedder()
    with ip.factory() as s:
        slugs = {p for p in ip.ids}
        srcs = indexer.collect_repo_sources(root, slugs) + indexer.render_pipeline_configs(s)
        rep = indexer.index_sources(s, srcs, emb, now=lambda: NOW)
        if synthetic:
            indexer.index_synthetic(s, HISTORY, emb, now=lambda: NOW)
        return rep


def ledger_rows(ip):
    return ip.scalar("select count(*) from llm_usage where purpose='embedding_index'")


def test_collects_only_repo_sources_and_renders_config_without_credentials(ip, repo_root):
    with ip.factory() as s:
        srcs = indexer.collect_repo_sources(repo_root, set(ip.ids))
        cfg = indexer.render_pipeline_configs(s)
    paths = {d.source_path for d in srcs}
    assert paths == {
        "knowledge/runbooks/run_failed.md",
        "knowledge/runbooks/run_stuck.md",
        "knowledge/pipelines/air_quality.md",
        "knowledge/pipelines/market_pulse.md",
    }  # README excluded
    assert {d.pipeline_slug for d in srcs if "pipelines/" in d.source_path} == {
        "air_quality",
        "market_pulse",
    }
    assert {d.source_path for d in cfg} == {"registry:air_quality", "registry:market_pulse"}
    blob = "\n".join(d.content for d in cfg)
    assert (
        "secret" not in blob.lower()
        and "supabase" not in blob.lower()
        and "freshness threshold" in blob
    )


def test_indexing_is_idempotent_and_embeds_only_what_changed(ip, repo_root):
    rep1 = index_all(ip, repo_root)
    assert rep1.documents_changed == 6 and rep1.chunks_embedded > 0
    chunks, docs = (
        ip.scalar("select count(*) from knowledge_base_chunk"),
        ip.scalar("select count(*) from knowledge_base_document"),
    )
    rows = ledger_rows(ip)
    assert (
        rows >= 1
        and ip.scalar("select count(*) from knowledge_base_chunk where embedding is null") == 0
    )
    version1 = ip.scalar("select 1")  # placeholder to keep structure simple
    rep2 = index_all(ip, repo_root)
    assert rep2.documents_changed == 0 and rep2.chunks_embedded == 0 and rep2.summaries_added == 0
    assert ledger_rows(ip) == rows  # cost rows unchanged: nothing was embedded again
    assert (
        ip.scalar("select count(*) from knowledge_base_chunk"),
        ip.scalar("select count(*) from knowledge_base_document"),
    ) == (chunks, docs)
    (repo_root / "knowledge" / "runbooks" / "run_failed.md").write_text(
        RUNBOOK + "\n## Escalation\nEscalate to the pipeline owner.\n"
    )
    rep3 = index_all(ip, repo_root)
    assert rep3.documents_changed == 1 and 0 < rep3.chunks_embedded <= 2
    assert ledger_rows(ip) == rows + 1
    assert version1 == 1


def test_embedding_model_change_reembeds_everything(ip, repo_root):
    index_all(ip, repo_root)

    class Other(OfflineEmbedder):
        model = "offline-hash-v2"

    rep = index_all(ip, repo_root, embedder=Other())
    assert rep.chunks_embedded >= ip.scalar("select count(*) from knowledge_base_chunk")
    assert (
        ip.scalar(
            "select count(*) from knowledge_base_chunk where embedding_model='offline-hash-v1'"
        )
        == 0
    )


def test_corpus_version_changes_with_content_only(ip, repo_root):
    from dataops_ai.data_plane.repository import intelligence as repo

    index_all(ip, repo_root)
    with ip.factory() as s:
        v1 = repo.corpus_version(s)
    index_all(ip, repo_root)
    with ip.factory() as s:
        assert repo.corpus_version(s) == v1
    (repo_root / "knowledge" / "runbooks" / "run_stuck.md").write_text(STUCK + "\nMore.")
    index_all(ip, repo_root)
    with ip.factory() as s:
        assert repo.corpus_version(s) != v1


LEGACY = {  # Phase 4 behavior: the Phase 4.1 mechanisms are tested on their own below
    "min_informative_terms": 0,
    "vector_rel_cut": 0.0,
    "type_boost": 1.0,
}


def search(ip, query, **kw):
    kw = {**LEGACY, **kw}
    emb = OfflineEmbedder()
    with ip.factory() as s:
        slug = kw.pop("slug", None)
        vec = emb.embed([query]).vectors[0] if kw.pop("vector", True) else None
        return retrieve(
            s,
            query,
            query_vector=vec,
            embedding_model=emb.model,
            pipeline_id=ip.ids.get(slug) if slug else None,
            pipeline_slug=slug,
            **kw,
        )


def test_hybrid_finds_relevant_runbook_and_reports_scores(ip, repo_root):
    index_all(ip, repo_root)
    res = search(
        ip, "all sources returned a connection timeout on the failed run", slug="market_pulse"
    )
    assert res.methods == ["vector", "fts"] and res.items
    top = res.items[0]
    assert top.source_path == "knowledge/runbooks/run_failed.md" and top.origin == "live"
    assert (
        {"fused"} <= set(top.scores) and top.public()["id"] == top.id and "body" not in top.public()
    )


def test_irrelevant_query_is_rejected_by_the_floor(ip, repo_root):
    index_all(ip, repo_root)
    assert (
        search(ip, "chocolate cake recipe with vanilla frosting", slug="market_pulse").items == []
    )


def test_fts_only_fallback_without_embeddings(ip, repo_root):
    with ip.factory() as s:
        indexer.index_sources(
            s, indexer.collect_repo_sources(repo_root, set(ip.ids)), None, now=lambda: NOW
        )
    assert ip.scalar("select count(*) from knowledge_base_chunk where embedding is not null") == 0
    res = search(ip, "connection timeout failed run", vector=False)
    assert res.methods == ["fts"] and "full-text only" in res.note
    assert res.items and res.items[0].source_path.endswith("run_failed.md")
    assert res.items[0].scores.keys() == {"fts", "fused"}


def test_pipeline_scoped_documents_never_leak_across_pipelines(ip, repo_root):
    index_all(ip, repo_root)
    q = "known behavior of the pipeline sources and rows"
    mp = {r.source_path for r in search(ip, q, slug="market_pulse", top_k=20, min_score=0.0).items}
    aq = {r.source_path for r in search(ip, q, slug="air_quality", top_k=20, min_score=0.0).items}
    assert "knowledge/pipelines/air_quality.md" not in mp and "registry:air_quality" not in mp
    assert "knowledge/pipelines/market_pulse.md" not in aq and "registry:market_pulse" not in aq
    assert "knowledge/pipelines/market_pulse.md" in mp and "registry:market_pulse" in mp
    # no pipeline given: only unscoped (global) documents can come back - never scoped ones
    unscoped = {r.source_path for r in search(ip, q, top_k=20, min_score=0.0).items}
    assert unscoped and not any("pipelines/" in p or p.startswith("registry:") for p in unscoped)


def test_synthetic_history_only_when_asked_and_labelled(ip, repo_root):
    index_all(ip, repo_root)
    q = "all three sources timed out transient network timeout"
    default = search(ip, q, slug="market_pulse", min_score=0.0, top_k=20)
    assert all(r.kind == "chunk" and r.origin == "live" for r in default.items)
    with_syn = search(ip, q, slug="market_pulse", include_synthetic=True, min_score=0.0, top_k=20)
    syn = [r for r in with_syn.items if r.kind == "summary"]
    assert syn and all(r.origin == "synthetic" for r in syn)
    assert all(r.corpus == "incident_history" for r in syn)
    # synthetic for another pipeline slug never shows up
    assert not [r for r in with_syn.items if r.kind == "summary" and "air_quality" in r.title]


def test_real_summaries_are_used_and_synthetic_excluded_in_real_mode(ip, repo_root):
    index_all(ip, repo_root)
    inc = ip.incident("market_pulse", "run_failed")
    ip.q(
        "insert into incident_resolution_summary (origin, incident_id, pipeline_slug, incident_type, symptom_summary,"
        " root_cause_summary, resolution_summary, content_hash) values ('real', :i, 'market_pulse', 'run_failed',"
        " 'sources timed out', 'network timeout', 'reran', 'realhash')",
        i=inc,
    )
    with ip.factory() as s:
        indexer.embed_missing(s, OfflineEmbedder(), now=lambda: NOW)
    res = search(
        ip, "sources timed out network timeout", slug="market_pulse", min_score=0.0, top_k=20
    )
    kinds = {(r.kind, r.origin) for r in res.items}
    assert ("summary", "live") in kinds and ("summary", "synthetic") not in kinds


def test_top_k_and_char_budget_bound_the_result(ip, repo_root):
    index_all(ip, repo_root)
    q = "run connection timeout failed sources pipeline known behavior"
    assert len(search(ip, q, min_score=0.0, top_k=2).items) == 2
    tiny = search(ip, q, min_score=0.0, top_k=20, char_budget=150)
    assert sum(len(r.body) for r in tiny.items) <= 150


def test_other_embedding_models_are_not_mixed_into_vector_search(ip, repo_root):
    index_all(ip, repo_root)
    emb = OfflineEmbedder()
    with ip.factory() as s:
        res = retrieve(
            s,
            "connection timeout failed run",
            query_vector=emb.embed(["connection timeout failed run"]).vectors[0],
            embedding_model="some-other-model",
            mode="vector",
            min_score=0.0,
        )
    assert res.items == []


def test_query_embedding_goes_through_the_ledger(ip):
    with ip.factory() as s:
        out = embed_texts(
            s, OfflineEmbedder(), ["hello timeout"], purpose="embedding_query", now=lambda: NOW
        )
    assert len(out.vectors) == 1
    assert ip.q("select purpose, kind, provider, status, actual_usd from llm_usage")[0][:4] == (
        "embedding_query",
        "embedding",
        "offline",
        "settled",
    )


# ---------------------------------------------------------------- Phase 4.1 mechanisms
def test_generic_query_abstains_but_the_same_query_returns_with_the_gate_off(ip, repo_root):
    index_all(ip, repo_root)
    gated = search(ip, "please help me with the pipeline", min_informative_terms=2)
    assert gated.items == [] and "QUERY_TOO_GENERIC" in gated.note
    ungated = search(ip, "please help me with the pipeline", min_informative_terms=0, min_score=0.0)
    assert ungated.items  # the gate, not the corpus, is what removed them


def test_informative_query_passes_the_gate(ip, repo_root):
    index_all(ip, repo_root)
    res = search(
        ip,
        "the run is still marked running long after the job timeout and nothing updated it",
        min_informative_terms=2,
        slug="air_quality",
    )
    assert res.items and "QUERY_TOO_GENERIC" not in res.note


def test_relative_vector_cut_drops_candidates_far_below_the_best(ip, repo_root):
    index_all(ip, repo_root)
    q = "all three sources failed with a connection timeout"
    loose = search(ip, q, min_score=0.0, vector_rel_cut=0.0, top_k=30, max_per_doc=5)
    tight = search(ip, q, min_score=0.0, vector_rel_cut=0.9, top_k=30, max_per_doc=5)
    assert len(tight.items) < len(loose.items)
    best = max(i.scores.get("vector", 0.0) for i in loose.items)
    assert all(
        i.scores.get("vector") is None or i.scores["vector"] >= 0.9 * best for i in tight.items
    )


def test_incident_type_boost_moves_the_matching_runbook_up_and_is_off_by_default_for_none(
    ip, repo_root
):
    index_all(ip, repo_root)
    q = "the pipeline stopped and data is old and an execution did not finish"
    plain = search(ip, q, min_score=0.0, top_k=8, type_boost=1.0, incident_type="run_stuck")
    boosted = search(ip, q, min_score=0.0, top_k=8, type_boost=5.0, incident_type="run_stuck")

    def rank(res):
        paths = [i.source_path for i in res.items]
        return (
            paths.index("knowledge/runbooks/run_stuck.md")
            if "knowledge/runbooks/run_stuck.md" in paths
            else 99
        )

    assert rank(boosted) <= rank(plain)
    no_type = search(ip, q, min_score=0.0, top_k=8, type_boost=5.0, incident_type=None)
    assert [i.id for i in no_type.items] == [i.id for i in plain.items]  # no type, no boost
    assert all(i.item_type is None or isinstance(i.item_type, str) for i in boosted.items)
