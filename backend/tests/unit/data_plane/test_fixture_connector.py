import json
from datetime import UTC, datetime

from dataops_ai.data_plane.collectors.base import ConnectorTarget
from dataops_ai.data_plane.collectors.fixture import FIXTURE_DIR, FixtureConnector
from dataops_ai.data_plane.normalize import normalize_run

AQ = ConnectorTarget(
    "air_quality", "air_quality_pipeline_runs", "unconfigured-air_quality", True, None
)
MP = ConnectorTarget("market_pulse", "pipeline_runs", "unconfigured-market_pulse", False, None)


def test_keyset_and_keys_and_since():
    c = FixtureConnector()
    page = c.fetch_runs_after(AQ, None, 5)
    assert [r["id"] for r in page] == [1, 2, 3, 4, 5]
    assert [r["id"] for r in c.fetch_runs_after(AQ, 22, 50)] == [23, 24]
    keys = [page[0]["run_id"], page[2]["run_id"]]
    assert [r["id"] for r in c.fetch_runs_by_keys(AQ, keys)] == [1, 3]
    assert [r["id"] for r in c.fetch_runs_by_keys(MP, ["100", "101", "999"])] == [100, 101]
    since = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    assert all(r["id"] >= 6 for r in c.fetch_runs_since(AQ, since, None, 100))
    assert (
        c.fetch_runs_since(MP, datetime(2026, 12, 14, 3, 0, tzinfo=UTC), 120, 100)[0]["id"] == 121
    )


def test_fixtures_are_synthetic_and_every_row_normalizes():
    now = datetime(2026, 12, 20, tzinfo=UTC)
    for target in (AQ, MP):
        rows = json.loads((FIXTURE_DIR / f"{target.run_metadata_table}.json").read_text())
        statuses = {
            normalize_run(
                target.run_metadata_table, r, job_timeout_seconds=900, now=now
            ).normalized_status
            for r in rows
        }
        # fixtures deliberately cover partial / failed / unknown / (running or stuck)
        assert {"succeeded", "partial", "failed", "unknown"} <= statuses
    text = " ".join(p.read_text() for p in FIXTURE_DIR.glob("*.json"))
    assert "eyJ" not in text and "service_role" not in text  # no credential-shaped content


def test_injected_rows_override_fixtures():
    c = FixtureConnector({"pipeline_runs": [{"id": 1}]})
    assert c.fetch_runs_after(MP, None, 10) == [{"id": 1}]
    assert c.fetch_runs_after(AQ, None, 10) == []
