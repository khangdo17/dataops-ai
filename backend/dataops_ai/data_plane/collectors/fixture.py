"""FixtureConnector: serves synthetic JSON shipped in the repo. Zero network, zero credentials."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dataops_ai.data_plane.collectors.base import ConnectorError, ConnectorTarget, Row

FIXTURE_DIR = Path(__file__).parent / "fixtures"
_TIME_COLUMN = {"air_quality_pipeline_runs": "started_at", "pipeline_runs": "run_at"}


class FixtureConnector:
    def __init__(self, rows_by_table: dict[str, list[Row]] | None = None) -> None:
        """``rows_by_table`` overrides the shipped fixtures (tests inject their own rows)."""
        self._rows = rows_by_table

    def _table(self, target: ConnectorTarget) -> list[Row]:
        name = target.run_metadata_table
        if self._rows is not None:
            rows = self._rows.get(name, [])
        else:
            path = FIXTURE_DIR / f"{name}.json"
            if not path.is_file():
                raise ConnectorError(f"no fixture for table {name!r}")
            rows = json.loads(path.read_text())
        return sorted((dict(r) for r in rows), key=lambda r: r["id"])

    def fetch_runs_after(self, target: ConnectorTarget, after_id: int | None, limit: int):
        floor = after_id if after_id is not None else -1
        return [r for r in self._table(target) if r["id"] > floor][:limit]

    def fetch_runs_by_keys(self, target: ConnectorTarget, keys: Sequence[str]):
        wanted = set(keys)
        col = "run_id" if target.has_run_id_correlator else "id"
        return [r for r in self._table(target) if str(r[col]) in wanted]

    def fetch_runs_since(
        self, target: ConnectorTarget, since: datetime, after_id: int | None, limit: int
    ):
        col = _TIME_COLUMN[target.run_metadata_table]
        floor = after_id if after_id is not None else -1

        def started(row: Row) -> datetime:
            value: Any = row[col]
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)

        return [r for r in self._table(target) if r["id"] > floor and started(r) >= since][:limit]
