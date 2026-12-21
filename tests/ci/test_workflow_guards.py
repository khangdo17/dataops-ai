"""Static guards: the scheduled-collection workflow must stay disabled and secret-free until the
owner approves production collection (docs/adr/0009 §7). Text-based on purpose (no YAML dependency)."""
import re
from pathlib import Path

WF = (Path(__file__).resolve().parents[2] / ".github/workflows/scheduled-collection.yml").read_text()


def _active(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_no_active_schedule_trigger():
    assert not re.search(r"^\s*schedule:", _active(WF), re.M), "schedule: must stay commented out"
    assert not re.search(r"^\s*-\s*cron:", _active(WF), re.M)


def test_production_job_unreachable_from_manual_dispatch_and_gated_by_variable():
    prod = _active(WF).split("production-collection:")[1]
    cond = re.search(r"^\s*if:\s*(.+)$", prod, re.M).group(1)
    assert "github.event_name == 'schedule'" in cond
    assert "vars.PRODUCTION_COLLECTION_ENABLED == 'true'" in cond
    assert "workflow_dispatch" not in cond


def test_secrets_only_referenced_by_production_job():
    active = _active(WF)
    before_prod, prod = active.split("production-collection:")
    assert "secrets." not in before_prod
    assert "secrets." in prod


def test_fixture_rehearsal_cannot_touch_upstream():
    rehearsal = _active(WF).split("production-collection:")[0]
    assert "CONNECTOR_MODE: fixture" in rehearsal
    assert "ALLOW_UPSTREAM_ACCESS" not in rehearsal
    assert "environment:" not in _active(WF)  # no per-run approval gate (owner decision)
