"""Duck-typed view of the Phase 4 settings (``api.config.IntelligenceFields``).

Planes may not import ``api`` (rule R8), so the plane depends on this Protocol; ``Settings`` and
``DatabaseSettings`` satisfy it structurally. Tests may pass any object with these attributes.
"""

from __future__ import annotations

from typing import Protocol


class IntelSettings(Protocol):
    intelligence_enabled: bool
    llm_provider: str
    llm_live_enabled: bool
    llm_model_investigation: str
    llm_model_investigation_alt: str
    llm_model_embedding: str
    embedding_dimensions: int
    llm_reasoning_effort: str
    llm_max_input_tokens: int
    llm_max_output_tokens: int
    llm_timeout_seconds: int
    llm_transport_retries: int
    llm_content_retries: int
    intel_workers: int
    intel_lease_seconds: int
    retrieval_top_k: int
    retrieval_min_score: float
    retrieval_min_informative_terms: int
    retrieval_generic_df_ratio: float
    retrieval_vector_rel_cut: float
    retrieval_type_boost: float
    retrieval_vector_min_score: float | None
    retrieval_corroborate_below: float
    retrieval_instruction_guard: bool
    retrieval_min_history_slots: int
    retrieval_history_same_type_only: bool
    retrieval_max_history_slots: int | None
    retrieval_query_style: str
    retrieval_fusion: str
    evidence_max_blocks: int
