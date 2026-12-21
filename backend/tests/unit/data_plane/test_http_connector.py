"""HttpConnector against fake transports ONLY. No real host, no real credential, ever."""

import base64
import json
import logging
from datetime import UTC, datetime

import httpx
import pytest

from dataops_ai.data_plane.collectors.base import (
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorParseError,
    ConnectorTarget,
    ConnectorTransientError,
)
from dataops_ai.data_plane.collectors.http import (
    MAX_PAGE_SIZE,
    MAX_RESPONSE_BYTES,
    HttpConnector,
    validate_base_url,
)

KEY = "fake-test-key-aaaaaaaaaaaaaaaaaaaaaaaa"  # synthetic, not a credential
ENV = {"AIR_QUALITY_SUPABASE_KEY": KEY}
REF = "abcdefghijklmnopqrst"


def target(**kw):
    base = dict(
        slug="air_quality",
        run_metadata_table="air_quality_pipeline_runs",
        supabase_project_ref=REF,
        has_run_id_correlator=True,
        credential_reference="AIR_QUALITY_SUPABASE_KEY",
    )
    base.update(kw)
    return ConnectorTarget(**base)


class Recorder:
    def __init__(self, handler):
        self.requests: list[httpx.Request] = []
        self._h = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._h(request)


def make(handler=lambda r: httpx.Response(200, json=[]), env=ENV, allow=True):
    rec = Recorder(handler)
    return HttpConnector(
        allow_upstream_access=allow, transport=httpx.MockTransport(rec), environ=env
    ), rec


def test_refuses_without_allow_upstream_access():
    with pytest.raises(ConnectorConfigError, match="ALLOW_UPSTREAM_ACCESS"):
        HttpConnector(allow_upstream_access=False, transport=httpx.MockTransport(lambda r: None))


def test_get_only_https_supabase_host_and_auth_headers():
    c, rec = make(lambda r: httpx.Response(200, json=[{"id": 1}]))
    assert c.fetch_runs_after(target(), 5, 100) == [{"id": 1}]
    c.fetch_runs_by_keys(target(), ["a-b"])
    c.fetch_runs_since(target(), datetime(2026, 12, 1, tzinfo=UTC), 3, 10)
    assert len(rec.requests) == 3
    for req in rec.requests:
        assert req.method == "GET"
        assert req.url.scheme == "https" and req.url.host == f"{REF}.supabase.co"
        assert req.url.path == "/rest/v1/air_quality_pipeline_runs"
        assert req.headers["apikey"] == KEY
    assert rec.requests[0].url.params["id"] == "gt.5"
    assert rec.requests[0].url.params["order"] == "id.asc"


def test_page_size_is_capped():
    c, rec = make()
    c.fetch_runs_after(target(), None, 10_000)
    assert rec.requests[0].url.params["limit"] == str(MAX_PAGE_SIZE)


@pytest.mark.parametrize(
    "ref",
    ["unconfigured-air_quality", "", None, "x.invalid", "evil.example.com/x", "UPPER", "a" * 3],
)
def test_refuses_placeholder_or_malformed_project_ref(ref):
    c, rec = make()
    with pytest.raises(ConnectorConfigError):
        c.fetch_runs_after(target(supabase_project_ref=ref), None, 10)
    assert rec.requests == []  # refused before any request


@pytest.mark.parametrize(
    "url",
    [
        "http://abc.supabase.co",
        "https://evil.example.com",
        "https://supabase.co",
        "https://abc.supabase.co.evil.com",
        "https://user:pw@abc.supabase.co",
        "https://abc.supabase.co:8443",
        "ftp://abc.supabase.co",
    ],
)
def test_url_allowlist_refusals(url):
    with pytest.raises(ConnectorConfigError):
        validate_base_url(url)
    validate_base_url("https://abc123.supabase.co")


def test_refuses_missing_placeholder_and_service_role_credentials():
    c, rec = make(env={})
    with pytest.raises(ConnectorConfigError, match="not set"):
        c.fetch_runs_after(target(), None, 1)
    c, _ = make(env={"AIR_QUALITY_SUPABASE_KEY": "changeme-please"})
    with pytest.raises(ConnectorConfigError, match="placeholder"):
        c.fetch_runs_after(target(), None, 1)
    c, _ = make(env={"AIR_QUALITY_SERVICE_ROLE_KEY": KEY})
    with pytest.raises(ConnectorConfigError, match="service_role"):
        c.fetch_runs_after(target(credential_reference="AIR_QUALITY_SERVICE_ROLE_KEY"), None, 1)
    body = (
        base64.urlsafe_b64encode(json.dumps({"role": "service_role"}).encode()).decode().rstrip("=")
    )
    jwt = f"aaaaaaaa.{body}.bbbbbbbb"
    c, _ = make(env={"AIR_QUALITY_SUPABASE_KEY": jwt})
    with pytest.raises(ConnectorConfigError, match="service_role"):
        c.fetch_runs_after(target(), None, 1)
    c, _ = make()
    with pytest.raises(ConnectorConfigError, match="no credential reference"):
        c.fetch_runs_after(target(credential_reference=None), None, 1)
    assert rec.requests == []


def test_http_status_mapping():
    for status, exc in (
        (401, ConnectorAuthError),
        (403, ConnectorAuthError),
        (429, ConnectorTransientError),
        (503, ConnectorTransientError),
        (404, ConnectorParseError),
    ):
        c, _ = make(lambda r, s=status: httpx.Response(s, text="secret-body-must-not-leak"))
        with pytest.raises(exc) as ei:
            c.fetch_runs_after(target(), None, 1)
        assert "secret-body" not in str(ei.value)


def test_transport_errors_are_transient_and_do_not_leak_key():
    def boom(request):
        raise httpx.ConnectError("connection refused", request=request)

    c, _ = make(boom)
    with pytest.raises(ConnectorTransientError) as ei:
        c.fetch_runs_after(target(), None, 1)
    assert KEY not in str(ei.value)

    def slow(request):
        raise httpx.ReadTimeout("t", request=request)

    c, _ = make(slow)
    with pytest.raises(ConnectorTransientError):
        c.fetch_runs_after(target(), None, 1)


def test_parse_failures_and_response_size_cap():
    for resp in (
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"a": 1}),
        httpx.Response(200, json=[1, 2]),
    ):
        c, _ = make(lambda r, x=resp: x)
        with pytest.raises(ConnectorParseError):
            c.fetch_runs_after(target(), None, 1)
    c, _ = make(
        lambda r: httpx.Response(200, content=b"[" + b" " * (MAX_RESPONSE_BYTES + 10) + b"]")
    )
    with pytest.raises(ConnectorParseError, match="size cap"):
        c.fetch_runs_after(target(), None, 1)


def test_key_batches_and_key_validation():
    c, rec = make()
    c.fetch_runs_by_keys(target(), [f"id-{i}" for i in range(250)])
    assert len(rec.requests) == 3
    with pytest.raises(ConnectorParseError):
        c.fetch_runs_by_keys(target(), ["a),id=eq.1"])
    mp = target(run_metadata_table="pipeline_runs", has_run_id_correlator=False)
    with pytest.raises(ConnectorParseError):
        c.fetch_runs_by_keys(mp, ["12x"])


def test_redirects_are_not_followed():
    c, rec = make(lambda r: httpx.Response(302, headers={"location": "https://evil.example.com"}))
    with pytest.raises(ConnectorParseError):
        c.fetch_runs_after(target(), None, 1)
    assert len(rec.requests) == 1


def test_no_secret_in_captured_logs(caplog):
    caplog.set_level(logging.DEBUG)
    c, _ = make(lambda r: httpx.Response(401))
    with pytest.raises(ConnectorAuthError) as ei:
        c.fetch_runs_after(target(), None, 1)
    assert KEY not in caplog.text and KEY not in repr(ei.value)
