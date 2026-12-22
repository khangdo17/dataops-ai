"""Provider selection from settings. ``offline`` never touches the network or the ``openai`` SDK."""

from __future__ import annotations

from dataops_ai.intelligence_plane.providers.offline import OfflineEmbedder, OfflineLLMClient
from dataops_ai.intelligence_plane.providers.protocols import Embedder, LLMClient
from dataops_ai.intelligence_plane.settings import IntelSettings


def make_llm(settings: IntelSettings) -> LLMClient:
    if settings.llm_provider == "openai":
        from dataops_ai.intelligence_plane.providers.openai_client import OpenAILLMClient

        return OpenAILLMClient()
    return OfflineLLMClient()


def make_embedder(settings: IntelSettings) -> Embedder:
    if settings.llm_provider == "openai":
        from dataops_ai.intelligence_plane.providers.openai_client import OpenAIEmbedder

        return OpenAIEmbedder(
            settings.llm_model_embedding,
            settings.embedding_dimensions,
            timeout_seconds=settings.llm_timeout_seconds,
        )
    return OfflineEmbedder()
