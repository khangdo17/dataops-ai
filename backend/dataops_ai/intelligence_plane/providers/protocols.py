"""Provider contracts: ``LLMClient`` / ``Embedder`` protocols, typed errors, usage records."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class ProviderUsage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0


class ProviderError(Exception):
    """Base of the typed provider errors. ``usage`` is set when the provider reported it (the
    ledger then settles actual tokens instead of keeping the reservation as ``uncertain``)."""

    code = "PROVIDER_ERROR"
    #: True when the provider is known to have rejected the request before processing it, so the
    #: reservation can be released instead of kept as ``uncertain``.
    rejected_before_processing = False

    def __init__(self, detail: str = "", *, usage: ProviderUsage | None = None) -> None:
        super().__init__(detail or self.code)
        self.detail = detail or self.code
        self.usage = usage


class ProviderTimeout(ProviderError):
    code = "PROVIDER_TIMEOUT"


class ProviderRateLimited(ProviderError):
    code = "PROVIDER_RATE_LIMITED"
    rejected_before_processing = True


class ProviderSpendLimited(ProviderError):
    code = "PROVIDER_SPEND_LIMITED"
    rejected_before_processing = True


class ProviderRefusal(ProviderError):
    code = "PROVIDER_REFUSAL"


class ProviderBadResponse(ProviderError):
    code = "PROVIDER_BAD_RESPONSE"


class ProviderUnavailable(ProviderError):
    code = "PROVIDER_UNAVAILABLE"


@dataclass(frozen=True)
class LLMRequest:
    """One generation request. ``context`` is the structured, already-sanitized evidence the
    offline client reads; the prompt strings are what a live provider receives."""

    model: str
    system: str
    user: str
    schema_name: str
    schema: dict[str, Any]
    max_output_tokens: int
    reasoning_effort: str = "low"
    timeout_seconds: int = 45
    context: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMResult:
    parsed_json: dict[str, Any]
    usage: ProviderUsage
    raw_status: str = "completed"


@dataclass(frozen=True)
class EmbedResult:
    vectors: list[list[float]]
    usage: ProviderUsage


@runtime_checkable
class LLMClient(Protocol):
    provider: str

    def generate(self, request: LLMRequest) -> LLMResult: ...


@runtime_checkable
class Embedder(Protocol):
    provider: str
    model: str
    dimensions: int

    def embed(self, texts: list[str]) -> EmbedResult: ...
