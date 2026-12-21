"""Golden-row normalization for both pipelines + unknown-status and hashing rules (no DB)."""

from datetime import UTC, datetime

import pytest

from dataops_ai.data_plane.normalize import (
    UnsupportedTableError,
    canonical_json,
    normalize_run,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
AQ = "air_quality_pipeline_runs"
MP = "pipeline_runs"


def aq_row(**kw):
    row = {
        "id": 7,
        "run_id": "00000000-0000-4000-8000-000000000007",
        "status": "success",
        "rows_processed": 63,
        "rows_failed": 0,
        "error_message": None,
        "google_status": "disabled",
        "google_api_calls": 0,
        "open_meteo_status": "success",
        "open_meteo_api_calls": 126,
        "started_at": "2026-12-14T06:07:00Z",
        "ended_at": "2026-12-14T06:09:30Z",
    }
    row.update(kw)
    return row


def mp_row(**kw):
    row = {
        "id": 101,
        "run_at": "2026-12-14T00:15:00Z",
        "status": "success",
        "rows_written": 48,
        "duration_ms": 4301,
        "error_msg": None,
        "sources": {"crypto": True, "exchange": True, "vnindex": True},
    }
    row.update(kw)
    return row


def norm(table, raw, timeout=900, now=NOW):
    return normalize_run(table, raw, job_timeout_seconds=timeout, now=now)


def test_air_quality_golden_success_row():
    n = norm(AQ, aq_row())
    assert n.external_run_key == "00000000-0000-4000-8000-000000000007"
    assert n.external_id == 7
    assert n.normalized_status == "succeeded" and n.raw_status == "success"
    assert n.started_at == datetime(2026, 12, 14, 6, 7, tzinfo=UTC)
    assert n.duration_ms == 150_000
    assert (n.rows_processed, n.rows_failed) == (63, 0)
    assert n.error_summary is None and n.raw_error_detail is None
    by_key = {s.source_key: s for s in n.sources}
    assert by_key["google_aq"].status == "skipped" and by_key["google_aq"].api_calls == 0
    assert by_key["open_meteo_cams"].status == "succeeded"
    assert by_key["open_meteo_cams"].api_calls == 126
    assert n.source_payload["run_id"] == n.external_run_key  # raw row kept verbatim


def test_air_quality_partial_with_json_error_detail():
    err = '[{"district":"D7","stage":"om","error":"HTTP 503"}]'
    n = norm(
        AQ, aq_row(status="partial_success", open_meteo_status="partial_success", error_message=err)
    )
    assert n.normalized_status == "partial"
    assert n.raw_error_detail == [{"district": "D7", "stage": "om", "error": "HTTP 503"}]
    assert {s.source_key: s.status for s in n.sources}["open_meteo_cams"] == "partial"


def test_air_quality_running_becomes_stuck_after_job_timeout():
    raw = aq_row(status="running", ended_at=None, open_meteo_status=None)
    fresh = norm(AQ, raw, now=datetime(2026, 12, 14, 6, 10, tzinfo=UTC))
    assert fresh.normalized_status == "running"
    assert {s.source_key: s.status for s in fresh.sources}["open_meteo_cams"] == "running"
    stuck = norm(AQ, raw, now=datetime(2026, 12, 14, 6, 30, tzinfo=UTC))
    assert stuck.normalized_status == "stuck"
    assert stuck.content_hash == fresh.content_hash  # hash covers raw mutable fields only


def test_market_pulse_golden_rows():
    n = norm(MP, mp_row(), timeout=300)
    assert (n.external_run_key, n.external_id) == ("101", 101)
    assert n.normalized_status == "succeeded"
    assert n.started_at == datetime(2026, 12, 14, 0, 15, tzinfo=UTC)
    assert n.duration_ms == 4301 and n.rows_processed == 48
    # derived: upstream run_at is the START and the row is written after the run finished
    assert n.ended_at == datetime(2026, 12, 14, 0, 15, 4, 301000, tzinfo=UTC)
    assert {s.source_key: s.status for s in n.sources} == {
        "crypto": "succeeded",
        "exchange": "succeeded",
        "vnindex": "succeeded",
    }
    f = norm(
        MP,
        mp_row(
            status="failed",
            error_msg="crypto: timeout",
            sources={"crypto": False, "exchange": False, "vnindex": False},
        ),
    )
    assert f.normalized_status == "failed" and f.raw_error_detail == {"message": "crypto: timeout"}
    assert {s.status for s in f.sources} == {"failed"}
    p = norm(
        MP, mp_row(status="partial", sources={"crypto": True, "exchange": False, "vnindex": True})
    )
    assert p.normalized_status == "partial"
    assert {s.source_key: s.status for s in p.sources}["exchange"] == "failed"


@pytest.mark.parametrize(
    "table,raw", [(AQ, aq_row(status="degraded")), (MP, mp_row(status="timeout"))]
)
def test_unknown_status_maps_to_unknown_never_failed_or_succeeded(table, raw):
    n = norm(table, raw)
    assert n.normalized_status == "unknown"
    assert n.unrecognized_status is True
    assert n.raw_status == raw["status"]  # verbatim


def test_unknown_source_status_is_unknown():
    n = norm(AQ, aq_row(open_meteo_status="partially_ok"))
    assert {s.source_key: s.status for s in n.sources}["open_meteo_cams"] == "unknown"
    m = norm(MP, mp_row(sources={"crypto": True, "exchange": True}))
    assert {s.source_key: s.status for s in m.sources}["vnindex"] == "unknown"
    m2 = norm(MP, mp_row(sources="garbage"))
    assert {s.status for s in m2.sources} == {"unknown"}


def test_content_hash_covers_children_and_is_key_order_independent():
    base = norm(AQ, aq_row())
    # only a per-source field changes -> parent hash must change (6.5)
    assert norm(AQ, aq_row(open_meteo_api_calls=999)).content_hash != base.content_hash
    assert norm(AQ, aq_row(google_status="failed")).content_hash != base.content_hash
    # own mutable field
    assert norm(AQ, aq_row(rows_failed=2)).content_hash != base.content_hash
    reordered = dict(reversed(list(aq_row().items())))
    assert norm(AQ, reordered).content_hash == base.content_hash
    assert canonical_json({"b": 1, "a": {"d": 1, "c": 2}}) == '{"a":{"c":2,"d":1},"b":1}'


def test_error_text_is_sanitized():
    n = norm(
        AQ,
        aq_row(
            status="failed", error_message="connect postgresql://u:pw@h/db failed password=hunter2"
        ),
    )
    assert "pw@" not in n.error_summary and "hunter2" not in n.error_summary
    assert "[REDACTED]" in n.error_summary
    m = norm(MP, mp_row(error_msg="x" * 5000))
    assert len(m.error_summary) <= 2000


@pytest.mark.parametrize(
    "table,raw",
    [
        (AQ, {"id": 1, "status": "success"}),
        (MP, {"status": "success"}),
        (MP, mp_row(run_at="nope")),
    ],
)
def test_unusable_rows_are_rejected_not_crashed(table, raw):
    with pytest.raises(ValueError):
        norm(table, raw)


def test_unsupported_table():
    with pytest.raises(UnsupportedTableError):
        norm("other", {})
