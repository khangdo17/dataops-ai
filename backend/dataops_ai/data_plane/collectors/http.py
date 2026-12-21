"""HttpConnector: GET-only PostgREST reads against ``<ref>.supabase.co`` over https.

Safety controls (each covered by tests against fake transports only; never a real host):
  * refuses unless ALLOW_UPSTREAM_ACCESS; refuses placeholder project refs (``unconfigured-``);
  * https only, host must match ``*.supabase.co`` (SSRF allowlist), no redirects followed;
  * the only HTTP method issued is GET; response and page-size caps; timeouts;
  * the credential is resolved from the env var NAMED by the DB reference at call time, is never
    stored/logged/returned, and a ``service_role`` key (by name or JWT role claim) is refused.
"""

from __future__ import annotations

import base64
import json
import os
import re
from collections.abc import Sequence
from datetime import datetime
from urllib.parse import quote, urlsplit

import httpx

from dataops_ai.data_plane.collectors.base import (
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorParseError,
    ConnectorTarget,
    ConnectorTransientError,
    Row,
)

ALLOWED_HOST_SUFFIX = ".supabase.co"
MAX_PAGE_SIZE = 500
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_KEYS_PER_REQUEST = 100
TIMEOUT_SECONDS = 10.0
_PROJECT_REF = re.compile(r"^[a-z0-9]{8,40}$")
_PLACEHOLDER_MARKERS = ("changeme", "placeholder", "example", "your_", "your-", "dummy", "todo")
_TIME_COLUMN = {"air_quality_pipeline_runs": "started_at", "pipeline_runs": "run_at"}
_TABLES = frozenset(_TIME_COLUMN)


def is_placeholder_ref(ref: str | None) -> bool:
    return not ref or ref.startswith("unconfigured-") or ".invalid" in ref


def validate_base_url(url: str) -> None:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https":
        raise ConnectorConfigError("refused: upstream URL must be https")
    if not host.endswith(ALLOWED_HOST_SUFFIX) or host == ALLOWED_HOST_SUFFIX.lstrip("."):
        raise ConnectorConfigError("refused: upstream host is not on the *.supabase.co allowlist")
    if parts.username or parts.password or (parts.port not in (None, 443)):
        raise ConnectorConfigError("refused: upstream URL must not carry userinfo or a port")


def _jwt_role(token: str) -> str | None:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("role")
    except Exception:  # noqa: BLE001 - not a JWT, nothing to learn
        return None


class HttpConnector:
    def __init__(
        self,
        *,
        allow_upstream_access: bool,
        transport: httpx.BaseTransport | None = None,
        environ: dict[str, str] | None = None,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        if not allow_upstream_access:
            raise ConnectorConfigError("refused: ALLOW_UPSTREAM_ACCESS is not true")
        self._environ = environ  # None -> os.environ read at call time
        self._client = httpx.Client(
            transport=transport, timeout=timeout, follow_redirects=False, trust_env=False
        )

    def close(self) -> None:
        self._client.close()

    # -- request plumbing -------------------------------------------------------------------
    def _api_key(self, target: ConnectorTarget) -> str:
        ref = target.credential_reference
        if not ref:
            raise ConnectorConfigError("refused: no credential reference configured")
        if "SERVICE_ROLE" in ref.upper():
            raise ConnectorConfigError("refused: service_role credentials are never allowed")
        env = self._environ if self._environ is not None else os.environ
        value = env.get(ref, "").strip()
        if not value:
            raise ConnectorConfigError(f"refused: environment variable {ref} is not set")
        if any(m in value.lower() for m in _PLACEHOLDER_MARKERS):
            raise ConnectorConfigError(f"refused: {ref} holds a placeholder value")
        if _jwt_role(value) == "service_role":
            raise ConnectorConfigError("refused: service_role credentials are never allowed")
        return value

    def _base_url(self, target: ConnectorTarget) -> str:
        if target.run_metadata_table not in _TABLES:
            raise ConnectorConfigError("refused: unsupported run-metadata table")
        ref = target.supabase_project_ref
        if is_placeholder_ref(ref) or not _PROJECT_REF.match(ref or ""):
            raise ConnectorConfigError("refused: supabase project ref is a placeholder/invalid")
        url = f"https://{ref}{ALLOWED_HOST_SUFFIX}"
        validate_base_url(url)
        return url

    def _get(self, target: ConnectorTarget, params: dict[str, str]) -> list[Row]:
        base = self._base_url(target)
        key = self._api_key(target)
        url = f"{base}/rest/v1/{target.run_metadata_table}"
        headers = {"apikey": key, "Authorization": f"Bearer {key}", "Accept": "application/json"}
        try:
            with self._client.stream("GET", url, params=params, headers=headers) as resp:
                status = resp.status_code
                if status in (401, 403):
                    raise ConnectorAuthError(f"upstream rejected credentials (HTTP {status})")
                if status == 429 or status >= 500:
                    raise ConnectorTransientError(f"upstream unavailable (HTTP {status})")
                if status != 200:
                    raise ConnectorParseError(f"unexpected upstream status (HTTP {status})")
                chunks, size = [], 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > MAX_RESPONSE_BYTES:
                        raise ConnectorParseError("upstream response exceeds the size cap")
                    chunks.append(chunk)
        except httpx.TimeoutException as exc:
            raise ConnectorTransientError("upstream request timed out") from exc
        except httpx.TransportError as exc:
            raise ConnectorTransientError(
                f"upstream transport error ({type(exc).__name__})"
            ) from exc
        try:
            data = json.loads(b"".join(chunks))
        except ValueError as exc:
            raise ConnectorParseError("upstream response is not valid JSON") from exc
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise ConnectorParseError("upstream response is not a JSON array of objects")
        return data

    # -- Connector protocol -----------------------------------------------------------------
    def fetch_runs_after(self, target: ConnectorTarget, after_id: int | None, limit: int):
        params = {"select": "*", "order": "id.asc", "limit": str(min(limit, MAX_PAGE_SIZE))}
        if after_id is not None:
            params["id"] = f"gt.{int(after_id)}"
        return self._get(target, params)

    def fetch_runs_by_keys(self, target: ConnectorTarget, keys: Sequence[str]):
        rows: list[Row] = []
        col = "run_id" if target.has_run_id_correlator else "id"
        for i in range(0, len(keys), MAX_KEYS_PER_REQUEST):
            batch = keys[i : i + MAX_KEYS_PER_REQUEST]
            if col == "id" and not all(k.isdigit() for k in batch):
                raise ConnectorParseError("non-numeric key for an id-keyed table")
            if col == "run_id" and not all(re.fullmatch(r"[A-Za-z0-9-]{1,64}", k) for k in batch):
                raise ConnectorParseError("malformed run_id key")
            params = {
                "select": "*",
                "order": "id.asc",
                col: "in.(" + ",".join(quote(k, safe="-") for k in batch) + ")",
            }
            rows.extend(self._get(target, params))
        return rows

    def fetch_runs_since(
        self, target: ConnectorTarget, since: datetime, after_id: int | None, limit: int
    ):
        params = {
            "select": "*",
            "order": "id.asc",
            "limit": str(min(limit, MAX_PAGE_SIZE)),
            _TIME_COLUMN[target.run_metadata_table]: f"gte.{since.isoformat()}",
        }
        if after_id is not None:
            params["id"] = f"gt.{int(after_id)}"
        return self._get(target, params)
