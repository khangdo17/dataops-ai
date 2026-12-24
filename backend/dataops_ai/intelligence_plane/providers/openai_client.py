"""OpenAI provider (Responses API). The ONLY module allowed to import the ``openai`` SDK (R10).

Live use needs every gate in ``docs/PHASE4_CONTRACT.md`` section 2; this module only performs the
call. The API key is read from the environment at call time, never stored on the object, logged,
echoed or put into ``repr``/errors. ``store=false`` and **no tools** are sent. Tested only through
an injected fake HTTP transport (``http_client``): it is never exercised for real in this phase.
"""

from __future__ import annotations

import json
import os
from typing import Any

from dataops_ai.intelligence_plane.providers.protocols import (
    EmbedResult,
    LLMRequest,
    LLMResult,
    ProviderBadResponse,
    ProviderError,
    ProviderRateLimited,
    ProviderRefusal,
    ProviderSpendLimited,
    ProviderTimeout,
    ProviderUnavailable,
    ProviderUsage,
)

API_KEY_ENV = "OPENAI_API_KEY"
PROVIDER = "openai"


def api_key_present() -> bool:
    """Whether a key is configured. Returns a boolean only; the value never leaves this module."""
    return bool(os.environ.get(API_KEY_ENV, "").strip())


def _key() -> str:
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        raise ProviderUnavailable("NO_API_KEY")
    return key


def parse_usage(payload: dict[str, Any] | None) -> ProviderUsage:
    u = payload or {}
    return ProviderUsage(
        input_tokens=int(u.get("input_tokens") or 0),
        cached_input_tokens=int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0),
        output_tokens=int(u.get("output_tokens") or 0),
        reasoning_tokens=int((u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0),
    )


def build_request_body(request: LLMRequest) -> dict[str, Any]:
    """Responses API body: store=false, no tools, strict json_schema, capped output."""
    return {
        "model": request.model,
        "input": [
            {"role": "system", "content": request.system},
            {"role": "user", "content": request.user},
        ],
        "store": False,
        "reasoning": {"effort": request.reasoning_effort},
        "max_output_tokens": request.max_output_tokens,
        "text": {
            "format": {
                "type": "json_schema",
                "name": request.schema_name,
                "strict": True,
                "schema": request.schema,
            }
        },
    }


def _map_error(exc: Exception) -> ProviderError:  # noqa: PLR0911
    import openai

    if isinstance(exc, openai.APITimeoutError):
        return ProviderTimeout("request timed out")
    if isinstance(exc, openai.APIConnectionError):
        return ProviderUnavailable("connection error")
    if isinstance(exc, openai.APIStatusError):
        code = ""
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            err = body.get("error", body)
            code = str(err.get("code") or err.get("type") or "") if isinstance(err, dict) else ""
        status = exc.status_code
        if status == 429:
            if code.endswith("spend_limit_exceeded") or code == "insufficient_quota":
                return ProviderSpendLimited(code or "spend limit")
            return ProviderRateLimited(code or "rate limited")
        if status >= 500:
            return ProviderUnavailable(f"upstream status {status}")
        return ProviderBadResponse(f"status {status} {code}".strip())
    return ProviderBadResponse(type(exc).__name__)


class OpenAILLMClient:
    provider = PROVIDER

    def __init__(self, *, http_client: Any | None = None, base_url: str | None = None) -> None:
        self._http_client = http_client  # injected fake transport in tests
        self._base_url = base_url

    def __repr__(self) -> str:  # never any key material
        return "OpenAILLMClient()"

    def _sdk(self, timeout: float):
        import openai

        return openai.OpenAI(
            api_key=_key(),
            http_client=self._http_client,
            base_url=self._base_url,
            max_retries=0,  # retries are the machine's explicit, ledgered decision
            timeout=timeout,
        )

    def generate(self, request: LLMRequest) -> LLMResult:
        body = build_request_body(request)
        try:
            client = self._sdk(float(request.timeout_seconds))
            resp = client.responses.create(**body)
        except ProviderError:
            raise
        except Exception as exc:  # SDK errors are translated, nothing leaks
            raise _map_error(exc) from None
        data = resp.model_dump() if hasattr(resp, "model_dump") else dict(resp)
        usage = parse_usage(data.get("usage"))
        if data.get("status") == "incomplete":
            reason = (data.get("incomplete_details") or {}).get("reason", "unknown")
            raise ProviderBadResponse(f"incomplete: {reason}", usage=usage)
        text_parts: list[str] = []
        for item in data.get("output") or []:
            if item.get("type") != "message":
                continue
            for part in item.get("content") or []:
                if part.get("type") == "refusal":
                    raise ProviderRefusal("model refused", usage=usage)
                if part.get("type") == "output_text":
                    text_parts.append(part.get("text", ""))
        if data.get("status") not in (None, "completed") or not text_parts:
            raise ProviderBadResponse("no completed output_text", usage=usage)
        try:
            parsed = json.loads("".join(text_parts))
        except ValueError:
            raise ProviderBadResponse("output is not valid JSON", usage=usage) from None
        if not isinstance(parsed, dict):
            raise ProviderBadResponse("output is not a JSON object", usage=usage)
        return LLMResult(parsed, usage, str(data.get("status") or "completed"))


class OpenAIEmbedder:
    provider = PROVIDER

    def __init__(
        self,
        model: str = "text-embedding-3-small",
        dimensions: int = 1536,
        *,
        http_client: Any | None = None,
        base_url: str | None = None,
        timeout_seconds: int = 45,
    ) -> None:
        self.model = model
        self.dimensions = dimensions
        self._http_client = http_client
        self._base_url = base_url
        self._timeout = timeout_seconds

    def __repr__(self) -> str:
        return f"OpenAIEmbedder(model={self.model!r})"

    def embed(self, texts: list[str]) -> EmbedResult:
        import openai

        try:
            client = openai.OpenAI(
                api_key=_key(),
                http_client=self._http_client,
                base_url=self._base_url,
                max_retries=0,
                timeout=float(self._timeout),
            )
            resp = client.embeddings.create(
                model=self.model, input=texts, dimensions=self.dimensions, encoding_format="float"
            )
        except ProviderError:
            raise
        except Exception as exc:
            raise _map_error(exc) from None
        data = resp.model_dump() if hasattr(resp, "model_dump") else dict(resp)
        rows = sorted(data.get("data") or [], key=lambda r: r.get("index", 0))
        vectors = [list(map(float, r["embedding"])) for r in rows]
        if len(vectors) != len(texts) or any(len(v) != self.dimensions for v in vectors):
            raise ProviderBadResponse("embedding count/dimension mismatch")
        u = data.get("usage") or {}
        return EmbedResult(vectors, ProviderUsage(input_tokens=int(u.get("prompt_tokens") or 0)))
