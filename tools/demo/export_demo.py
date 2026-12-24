"""Export the public demo's recorded data by driving the real application.

    DATABASE_URL=postgresql+psycopg://.../dataops_test \
        uv run --project backend python tools/demo/export_demo.py

It creates a throwaway schema, seeds the registry and knowledge base, runs every simulation
scenario through the real API (detection, offline investigation, recovery, validation) and writes
frontend/src/demo/data.json. Only simulated rows are exported. No network, no LLM, no upstream.
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))

from alembic import command
from dataops_ai.api.app import create_app
from dataops_ai.api.config import Settings
from dataops_ai.api.routers.common import get_now
from dataops_ai.bootstrap import create_operator
from dataops_ai.cli import main as cli
from dataops_ai.data_plane.migration_runner import alembic_config
from dataops_ai.intelligence_plane.investigation.runtime import IntelligenceRuntime
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from tests._dbguard import evidence_present

OUT = REPO / "frontend" / "src" / "demo" / "data.json"
START = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
PASSWORD = "demo-export-only-" + uuid.uuid4().hex

# scenario -> (pipeline template, recommended action the walkthrough approves)
PLAN = {
    "pipeline_failure": ("air_quality", "advisory_retry"),
    "stuck_run": ("market_pulse", "force_finalize_stuck_run"),
    "partial_failure_streak": ("market_pulse", "advisory_retry"),
    "freshness_sla_breach": ("air_quality", "advisory_retry"),
    "schema_drift": ("air_quality", "acknowledge_and_monitor"),
    "connector_unavailable": ("market_pulse", "acknowledge_and_monitor"),
}


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=20)
        return self.now


def without_run_keys(value: object) -> object:
    """Drop external_run_key: unused by the demo, and secret scanners flag the field name."""
    if isinstance(value, dict):
        return {
            k: without_run_keys(v) for k, v in value.items() if k != "external_run_key"
        }
    if isinstance(value, list):
        return [without_run_keys(v) for v in value]
    return value


def main() -> int:
    import os

    base = os.environ.get("DATABASE_URL")
    if not base:
        print("DATABASE_URL is required (use a test database)", file=sys.stderr)
        return 2
    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        reason = evidence_present(conn)
        if reason:
            print(f"refusing to use this database: {reason}", file=sys.stderr)
            return 2
        schema = f"dataops_demo_{uuid.uuid4().hex[:10]}"
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = make_url(base).update_query_dict(
        {"options": f"-csearch_path={schema},public"}
    )
    url = url.render_as_string(hide_password=False)
    try:
        OUT.write_text(
            json.dumps(without_run_keys(export(url)), indent=1, sort_keys=True) + "\n"
        )
        print(f"wrote {OUT.relative_to(REPO)} ({OUT.stat().st_size} bytes)")
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
    return 0


def export(url: str) -> dict:
    import os

    command.upgrade(alembic_config(url), "head")
    os.environ.update(DATABASE_URL=url, APP_ENV="test", JWT_SECRET=uuid.uuid4().hex * 2)
    for args in (
        ["registry", "seed"],
        ["kb", "index", "--offline", "--synthetic", "--repo-root", str(REPO)],
    ):
        if cli(args) != 0:
            raise RuntimeError(f"cli {args[0]} failed")
    settings = Settings(
        app_env="test",
        database_url=url,
        jwt_secret=os.environ["JWT_SECRET"],
        intelligence_enabled=True,
        llm_provider="offline",
        llm_live_enabled=False,
        # the 0.35 floor was calibrated on real embeddings; the offline hashing embedder used here
        # never reaches it. Demo export only: runtime defaults are unchanged.
        retrieval_corroborate_below=0.0,
    )
    app = create_app(settings)
    clock = Clock()
    app.dependency_overrides[get_now] = clock
    with app.state.session_factory() as s:
        create_operator(
            s,
            email="demo@example.test",
            password=PASSWORD,
            role="admin",
            recovery_execute=True,
        )
    runtime = IntelligenceRuntime(
        app.state.session_factory, settings, clock=clock, include_synthetic=True
    )
    # no lifespan: investigations are run synchronously below, so no worker threads are needed
    client = TestClient(app)
    token = client.post(
        "/api/v1/auth/login", json={"email": "demo@example.test", "password": PASSWORD}
    ).json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"

    def call(method: str, path: str, **kw):
        response = client.request(method, f"/api/v1{path}", **kw)
        if response.status_code >= 300:
            raise RuntimeError(
                f"{method} {path}: {response.status_code} {response.text}"
            )
        return response.json()

    catalogue = {s["key"]: s for s in call("GET", "/simulation/scenarios")["scenarios"]}
    scenarios = []
    for key, (template, action_type) in PLAN.items():
        sim = call(
            "POST",
            "/simulation/runs",
            json={"scenario_key": key, "pipeline_template": template},
        )
        incident_id, slug = sim["resulting_incident_id"], sim["pipeline_slug"]
        pipeline = call("GET", f"/pipelines/{slug}")
        runs = call("GET", f"/pipelines/{slug}/runs?limit=20")["items"]
        for run in runs:
            sources = call("GET", f"/pipelines/{slug}/runs/{run['id']}/sources")[
                "items"
            ]
            run["sources"] = {s["source"]: s["status"] for s in sources}
        freshness = call("GET", f"/pipelines/{slug}/freshness")
        incident = call("GET", f"/incidents/{incident_id}")
        call("POST", f"/incidents/{incident_id}/investigations")
        runtime.run_pending()
        investigation = call("GET", f"/incidents/{incident_id}/investigations")[
            "items"
        ][0]
        recommendations = call(
            "GET", f"/incidents/{incident_id}/recovery-recommendations"
        )

        action = call(
            "POST",
            f"/incidents/{incident_id}/recovery-actions",
            json={"action_type": action_type},
        )
        path = f"/recovery-actions/{action['id']}"
        call("POST", f"{path}/approve")
        call("POST", f"{path}/execute")
        action = call("POST", f"{path}/validate")
        if action["status"] == "validated":
            resolve = {"resolution_method": "automated_revalidation"}
        else:
            resolve = {
                "resolution_method": "manual_override",
                "resolution_reason": "Reviewed by the operator; nothing to retry.",
            }
        final = call("POST", f"/incidents/{incident_id}/resolve", json=resolve)
        scenarios.append(
            {
                **catalogue[key],
                "pipeline": template,
                "action_type": action_type,
                "freshness": freshness,
                "schedule_seconds": pipeline["declared_schedule_interval_seconds"],
                "runs": runs,
                "incident": incident,
                "investigation": investigation,
                "recommendations": recommendations,
                "action": action,
                "final_state": final["lifecycle_state"],
                "timeline": call("GET", f"/incidents/{incident_id}/timeline?limit=100")[
                    "items"
                ],
                "audit": call("GET", f"{path}/audit"),
            }
        )
    app.state.engine.dispose()
    return {
        "recorded_from": "synthetic failure scenarios run through the DataOps AI engine",
        "investigation_provider": "deterministic offline provider (no language model)",
        "scenarios": scenarios,
    }


if __name__ == "__main__":
    sys.exit(main())
