"""Table-driven three-way observed-health rules (docs/PHASE2_CONTRACT.md section 7)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from dataops_ai.api.routers.freshness_rules import (
    LAST_POLL_ERROR_MAX_CHARS,
    compute_health,
    sanitize_poll_error,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
THRESHOLD = 4500
OK_POLL = NOW - timedelta(minutes=5)


def case(**kw):
    base = dict(
        connector_status="ok",
        consecutive_poll_failures=0,
        last_successful_poll_at=OK_POLL,
        latest_run_status="succeeded",
        last_known_run_at=NOW - timedelta(seconds=600),
        freshness_threshold_seconds=THRESHOLD,
        connector_unavailable_threshold=3,
        now=NOW,
    )
    base.update(kw)
    return base


CASES = [
    # id, overrides, expected (health, breached)
    ("fresh-succeeded", {}, ("healthy", False)),
    ("fresh-partial", {"latest_run_status": "partial"}, ("healthy", False)),
    ("fresh-running", {"latest_run_status": "running"}, ("healthy", False)),
    ("fresh-unknown-status", {"latest_run_status": "unknown"}, ("healthy", False)),
    (
        "exactly-at-threshold",
        {"last_known_run_at": NOW - timedelta(seconds=THRESHOLD)},
        ("healthy", False),
    ),
    (
        "one-second-over",
        {"last_known_run_at": NOW - timedelta(seconds=THRESHOLD + 1)},
        ("failed", True),
    ),
    ("latest-failed-and-fresh", {"latest_run_status": "failed"}, ("failed", True)),
    ("latest-stuck-and-fresh", {"latest_run_status": "stuck"}, ("failed", True)),
    (
        "stale-succeeded",
        {"last_known_run_at": NOW - timedelta(hours=10)},
        ("failed", True),
    ),
    # connector error: debounce at 3
    (
        "connector-error-1-failure",
        {"connector_status": "error", "consecutive_poll_failures": 1},
        ("healthy", False),
    ),
    (
        "connector-error-2-failures",
        {"connector_status": "error", "consecutive_poll_failures": 2},
        ("healthy", False),
    ),
    (
        "connector-error-3-failures",
        {"connector_status": "error", "consecutive_poll_failures": 3},
        ("unknown", None),
    ),
    (
        "connector-error-9-failures",
        {"connector_status": "error", "consecutive_poll_failures": 9},
        ("unknown", None),
    ),
    # unknown must beat a stale/failed pipeline signal: never breached while blind
    (
        "connector-blind-and-stale",
        {
            "connector_status": "error",
            "consecutive_poll_failures": 5,
            "last_known_run_at": NOW - timedelta(days=3),
        },
        ("unknown", None),
    ),
    (
        "connector-blind-and-failed-run",
        {
            "connector_status": "error",
            "consecutive_poll_failures": 5,
            "latest_run_status": "failed",
        },
        ("unknown", None),
    ),
    # connector recovered (status ok, failures reset) -> pipeline signal applies again
    ("recovered-stale", {"last_known_run_at": NOW - timedelta(hours=10)}, ("failed", True)),
    # never a successful poll
    ("never-polled", {"last_successful_poll_at": None}, ("unknown", None)),
    (
        "never-polled-with-old-rows",
        {"last_successful_poll_at": None, "last_known_run_at": NOW - timedelta(days=9)},
        ("unknown", None),
    ),
    # well-formed 'failed' data with a healthy connector is a pipeline signal, not unknown
    (
        "failed-run-healthy-connector",
        {"latest_run_status": "failed", "last_known_run_at": NOW},
        ("failed", True),
    ),
    # polled fine, nothing collected yet
    ("no-runs-yet", {"latest_run_status": None, "last_known_run_at": None}, ("unknown", None)),
]


@pytest.mark.parametrize(
    ("overrides", "expected"), [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_three_way_health(overrides, expected):
    h = compute_health(**case(**overrides))
    assert (h.observed_health, h.is_breached) == expected


@pytest.mark.parametrize("overrides", [c[1] for c in CASES], ids=[c[0] for c in CASES])
def test_breached_is_never_true_while_unknown(overrides):
    h = compute_health(**case(**overrides))
    if h.observed_health == "unknown":
        assert h.is_breached is None
    else:
        assert isinstance(h.is_breached, bool)
        assert h.is_breached == (h.observed_health == "failed")


class TestSanitizePollError:
    def test_none_and_empty(self):
        assert sanitize_poll_error(None) is None
        assert sanitize_poll_error("   ") is None

    def test_truncates_to_limit(self):
        out = sanitize_poll_error("timeout " * 100)
        assert out is not None
        assert len(out) <= LAST_POLL_ERROR_MAX_CHARS

    def test_strips_control_characters(self):
        assert sanitize_poll_error("a\x00b\nc\x1b[31m") == "a b c [31m"

    def test_redacts_secret_shaped_tokens(self):
        jwt = (
            "eyJhbGciOiJIUzI1NiJ9" + ".eyJyb2xlIjoic2VydmljZV9yb2xlIn0" + ".abcDEF123_-xyz"
        )  # synthetic
        out = sanitize_poll_error(f"401 from upstream apikey={jwt}")
        assert out is not None
        assert "eyJ" not in out and "[redacted]" in out
        opaque = "sb_secret_" + "A1b2C3d4" * 6
        assert opaque not in (sanitize_poll_error(f"bad key {opaque}") or "")

    def test_leaves_ordinary_messages_alone(self):
        assert sanitize_poll_error("connection timeout") == "connection timeout"


def test_debounce_threshold_comes_from_pipeline_setting():
    kw = dict(connector_status="error", consecutive_poll_failures=2)
    assert (
        compute_health(**case(connector_unavailable_threshold=2, **kw)).observed_health == "unknown"
    )
    assert (
        compute_health(**case(connector_unavailable_threshold=5, **kw)).observed_health != "unknown"
    )
