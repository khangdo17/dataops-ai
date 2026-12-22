"""The OpenAI client is exercised ONLY through an injected fake HTTP transport (no network)."""

from __future__ import annotations

import json
import logging
from decimal import Decimal

import httpx
import pytest

from dataops_ai.intelligence_plane.budget.errors import NoPrice
from dataops_ai.intelligence_plane.budget.pricing import (
    Price,
    actual_cost,
    estimate_tokens,
    require_price,
    worst_case_cost,
)
from dataops_ai.intelligence_plane.investigation.schema import SCHEMA_NAME, strict_output_schema
from dataops_ai.intelligence_plane.providers import openai_client as oc
from dataops_ai.intelligence_plane.providers.protocols import (
    LLMRequest,
    ProviderBadResponse,
    ProviderRateLimited,
    ProviderRefusal,
    ProviderSpendLimited,
    ProviderTimeout,
    ProviderUnavailable,
)

FAKE_KEY = "sk-test-PLANTED-FAKE-KEY-0123456789"  # planted fake, never a real credential
OUT = {
    "incident_summary": "s",
    "scope": "pipeline",
    "root_cause_hypotheses": [],
    "supporting_evidence": [],
    "contradicting_evidence": [],
    "missing_information": [],
    "recommended_diagnostic_actions": [],
    "outcome": "insufficient_evidence",
}


def req(**kw):
    base = dict(
        model="gpt-6-luna",
        system="SYS",
        user="USER",
        schema_name=SCHEMA_NAME,
        schema=strict_output_schema(),
        max_output_tokens=16000,
        reasoning_effort="low",
        timeout_seconds=45,
    )
    base.update(kw)
    return LLMRequest(**base)


def ok_body(text=None, status="completed", **extra):
    body = {
        "id": "resp_1",
        "object": "response",
        "status": status,
        "model": "gpt-6-luna",
        "output": [
            {
                "id": "m1",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [
                    {
                        "type": "output_text",
                        "text": json.dumps(OUT) if text is None else text,
                        "annotations": [],
                    }
                ],
            }
        ],
        "usage": {
            "input_tokens": 1200,
            "input_tokens_details": {"cached_tokens": 200},
            "output_tokens": 900,
            "output_tokens_details": {"reasoning_tokens": 700},
            "total_tokens": 2100,
        },
    }
    body.update(extra)
    return body


def client(handler):
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(wrapped))
    return oc.OpenAILLMClient(http_client=http, base_url="https://fake.invalid/v1"), seen


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)


def test_request_shape_store_false_no_tools_strict_schema_caps():
    c, seen = client(lambda r: httpx.Response(200, json=ok_body()))
    res = c.generate(req())
    assert len(seen) == 1
    r = seen[0]
    assert r.url.path.endswith("/responses") and r.headers["authorization"] == f"Bearer {FAKE_KEY}"
    body = json.loads(r.content)
    assert body["store"] is False and "tools" not in body and "tool_choice" not in body
    assert body["model"] == "gpt-6-luna" and body["max_output_tokens"] == 16000
    assert body["reasoning"] == {"effort": "low"}
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["name"] == SCHEMA_NAME
    assert fmt["schema"]["additionalProperties"] is False
    assert [m["role"] for m in body["input"]] == ["system", "user"]
    assert res.parsed_json == OUT and res.raw_status == "completed"


def test_usage_is_parsed_including_cached_and_reasoning():
    c, _ = client(lambda r: httpx.Response(200, json=ok_body()))
    u = c.generate(req()).usage
    assert (u.input_tokens, u.cached_input_tokens, u.output_tokens, u.reasoning_tokens) == (
        1200,
        200,
        900,
        700,
    )


def test_incomplete_maps_to_bad_response_and_keeps_usage():
    c, _ = client(
        lambda r: httpx.Response(
            200,
            json=ok_body(status="incomplete", incomplete_details={"reason": "max_output_tokens"}),
        )
    )
    with pytest.raises(ProviderBadResponse, match="max_output_tokens") as ei:
        c.generate(req())
    assert ei.value.usage.output_tokens == 900  # cost is still settled from usage


def test_refusal_maps_to_typed_error():
    body = ok_body()
    body["output"][0]["content"] = [{"type": "refusal", "refusal": "cannot help"}]
    c, _ = client(lambda r: httpx.Response(200, json=body))
    with pytest.raises(ProviderRefusal):
        c.generate(req())


@pytest.mark.parametrize("text", ["not json", "[1,2]", ""])
def test_bad_outputs(text):
    c, _ = client(lambda r: httpx.Response(200, json=ok_body(text=text)))
    with pytest.raises(ProviderBadResponse):
        c.generate(req())


def _err(status, code):
    return lambda r: httpx.Response(
        status, json={"error": {"message": "m", "type": "t", "code": code}}
    )


@pytest.mark.parametrize(
    "handler,exc",
    [
        (_err(429, "monthly_spend_limit_exceeded"), ProviderSpendLimited),
        (_err(429, "insufficient_quota"), ProviderSpendLimited),
        (_err(429, "rate_limit_exceeded"), ProviderRateLimited),
        (_err(500, "server_error"), ProviderUnavailable),
        (_err(503, "overloaded"), ProviderUnavailable),
        (_err(400, "invalid_request_error"), ProviderBadResponse),
    ],
)
def test_http_errors_are_mapped(handler, exc):
    c, seen = client(handler)
    with pytest.raises(exc):
        c.generate(req())
    assert len(seen) == 1  # SDK retries disabled: retries are the machine's ledgered decision


def test_timeout_and_connection_errors():
    def boom(kind):
        def h(request):
            raise kind("x", request=request)

        return h

    c, _ = client(boom(httpx.ReadTimeout))
    with pytest.raises(ProviderTimeout):
        c.generate(req())
    c, _ = client(boom(httpx.ConnectError))
    with pytest.raises(ProviderUnavailable):
        c.generate(req())


def test_missing_key_refuses_without_any_request(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    c, seen = client(lambda r: httpx.Response(200, json=ok_body()))
    with pytest.raises(ProviderUnavailable, match="NO_API_KEY"):
        c.generate(req())
    assert seen == [] and oc.api_key_present() is False


def test_key_never_in_repr_errors_or_logs(caplog):
    caplog.set_level(logging.DEBUG)
    c, _ = client(_err(500, "server_error"))
    with pytest.raises(ProviderUnavailable) as ei:
        c.generate(req())
    emb = oc.OpenAIEmbedder(
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))
        )
    )
    blob = " ".join([repr(c), repr(emb), str(ei.value), repr(ei.value), caplog.text, repr(req())])
    assert FAKE_KEY not in blob and "PLANTED" not in blob


def test_embedder_request_and_usage():
    def h(request):
        body = json.loads(request.content)
        assert body["model"] == "text-embedding-3-small" and body["dimensions"] == 1536
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "m",
                "data": [
                    {"object": "embedding", "index": 1, "embedding": [0.2] * 1536},
                    {"object": "embedding", "index": 0, "embedding": [0.1] * 1536},
                ],
                "usage": {"prompt_tokens": 42, "total_tokens": 42},
            },
        )

    emb = oc.OpenAIEmbedder(
        http_client=httpx.Client(transport=httpx.MockTransport(h)),
        base_url="https://fake.invalid/v1",
    )
    r = emb.embed(["a", "b"])
    assert r.vectors[0][0] == 0.1 and r.vectors[1][0] == 0.2 and r.usage.input_tokens == 42


def test_embedder_dimension_mismatch_is_bad_response():
    emb = oc.OpenAIEmbedder(
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    json={
                        "object": "list",
                        "model": "m",
                        "data": [{"object": "embedding", "index": 0, "embedding": [0.1] * 3}],
                        "usage": {"prompt_tokens": 1, "total_tokens": 1},
                    },
                )
            )
        ),
        base_url="https://fake.invalid/v1",
    )
    with pytest.raises(ProviderBadResponse):
        emb.embed(["a"])


# ------------------------------------------------------------------------------- pricing
class Row:
    def __init__(self, **kw):
        self.model, self.kind, self.as_of = "m", "chat", "2026-12-22"
        self.input_per_mtok, self.cached_input_per_mtok, self.output_per_mtok = (
            Decimal("0.10"),
            Decimal("0.01"),
            Decimal("0.50"),
        )
        self.__dict__.update(kw)


def test_require_price_fails_closed():
    for bad in (
        None,
        Row(kind="embedding"),
        Row(input_per_mtok=Decimal(0)),
        Row(output_per_mtok=None),
        Row(output_per_mtok=Decimal(0)),
    ):
        with pytest.raises(NoPrice):
            require_price(bad, "chat")
    assert require_price(
        Row(kind="embedding", output_per_mtok=None), "embedding"
    ).input_per_mtok == Decimal("0.10")


def test_cost_arithmetic_and_worst_case():
    p = require_price(Row(), "chat")
    # 1.2k in (200 cached) + 900 out: 1000*0.10 + 200*0.01 + 900*0.50 = 100+2+450 = 552 -> /1e6
    assert actual_cost(p, 1200, 200, 900) == Decimal("0.000552")
    assert worst_case_cost(p, 16000, 16000) == Decimal("0.009600")  # 1600 + 8000 = 9600 -> /1e6
    assert actual_cost(p, 1200, 0, 900) >= actual_cost(p, 1200, 200, 900)
    assert worst_case_cost(p, 10, 10) >= actual_cost(p, 10, 0, 10)
    assert Price.from_snapshot(p.snapshot()) == p
    assert estimate_tokens("a" * 10) == 4 and estimate_tokens("") == 0
