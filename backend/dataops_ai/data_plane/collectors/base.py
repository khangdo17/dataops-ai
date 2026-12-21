"""Connector protocol: read-only access to one upstream pipeline's run-metadata table.

Errors split cleanly (DATA_MODEL 3, connector_health):
  * ConnectorError  = transport / auth / parse / configuration failure -> connector health,
    never a pipeline-status change.
  * A well-formed upstream row whose status is ``failed`` is NOT an error here; it is data.
Per-source results are derived by the normalizer from each run row (DATA_MODEL 6.6), so the
protocol has no separate per-source fetch.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol


class ConnectorError(Exception):
    """Base class. ``transient`` errors may be retried within the per-run budget."""

    transient = False


class ConnectorTransientError(ConnectorError):
    transient = True


class ConnectorAuthError(ConnectorError):
    pass


class ConnectorParseError(ConnectorError):
    pass


class ConnectorConfigError(ConnectorError):
    """Refused before any request: placeholder ref, missing credential, access not allowed."""


@dataclass(frozen=True)
class ConnectorTarget:
    slug: str
    run_metadata_table: str
    supabase_project_ref: str
    has_run_id_correlator: bool
    credential_reference: str | None  # env var NAME, never a value


Row = dict[str, Any]


class Connector(Protocol):
    def fetch_runs_after(
        self, target: ConnectorTarget, after_id: int | None, limit: int
    ) -> list[Row]:
        """Rows with id > after_id ordered by id ascending (keyset), at most ``limit``."""

    def fetch_runs_by_keys(self, target: ConnectorTarget, keys: Sequence[str]) -> list[Row]:
        """Specific rows by external_run_key (watch list); missing keys are simply absent."""

    def fetch_runs_since(
        self, target: ConnectorTarget, since: datetime, after_id: int | None, limit: int
    ) -> list[Row]:
        """Rows started at/after ``since`` with id > after_id, ordered by id (reconciliation)."""
