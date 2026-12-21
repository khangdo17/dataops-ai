"""Registry management (idempotent, no network): seed | list | set-freshness | set-connector |
set-credential-ref. Registry is changed only through here in Phase 2 (ADR 0009 #1)."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable

from sqlalchemy.orm import Session

from dataops_ai.data_plane.repository import registry as reg
from dataops_ai.data_plane.repository import runs as run_repo
from dataops_ai.data_plane.repository.registry import PipelineSeed, SourceSeed

SECRET_REFERENCE_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
PROJECT_REF_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,62}$")

SEEDS: tuple[PipelineSeed, ...] = (
    PipelineSeed(
        slug="air_quality",
        display_name="Air Quality Monitoring Platform",
        run_metadata_table="air_quality_pipeline_runs",
        declared_schedule="cron: 7 * * * *",
        interval_seconds=3600,
        job_timeout_seconds=900,
        has_run_id_correlator=True,
        freshness_threshold_seconds=7200,
        credential_reference="AIR_QUALITY_SUPABASE_KEY",
        sources=(
            SourceSeed("google_aq", "Google Air Quality", is_optional=True),
            SourceSeed("open_meteo_cams", "Open-Meteo CAMS"),
        ),
    ),
    PipelineSeed(
        slug="market_pulse",
        display_name="Vietnam Market Pulse",
        run_metadata_table="pipeline_runs",
        declared_schedule="interval: 15 minutes",
        interval_seconds=900,
        job_timeout_seconds=300,
        has_run_id_correlator=False,
        freshness_threshold_seconds=4500,
        credential_reference="MARKET_PULSE_SUPABASE_KEY",
        sources=(
            SourceSeed("crypto", "Crypto prices"),
            SourceSeed("exchange", "Exchange rates"),
            SourceSeed("vnindex", "VN-Index"),
        ),
    ),
)


def validate_reference(reference: str) -> str | None:
    if not SECRET_REFERENCE_RE.match(reference):
        return "reference must be an environment variable NAME matching ^[A-Z][A-Z0-9_]{2,63}$"
    if "SERVICE_ROLE" in reference:
        return "service_role credentials are never allowed"
    return None


def run(session: Session, action: str, args: dict[str, object], out=print) -> int:
    if action == "seed":
        for seed in SEEDS:
            created = reg.seed_pipeline(session, seed)
            made = [k for k, v in created.items() if v]
            out(f"{seed.slug}: " + (f"created {', '.join(made)}" if made else "unchanged"))
        return 0
    if action == "list":
        for p, st in run_repo.pipelines_with_state(session):
            ref = reg.get_credential_reference(session, p.id)
            out(
                f"{p.slug}\tfreshness={p.freshness_threshold_seconds}s\t"
                f"project_ref={p.supabase_project_ref}\tcredential_ref={ref}\t"
                f"connector_health={st.connector_health if st else 'n/a'}"
            )
        return 0
    slug = str(args.get("slug"))
    if action == "set-freshness":
        seconds = int(args["seconds"])  # type: ignore[arg-type]
        if seconds <= 0:
            print("error: seconds must be positive", file=sys.stderr)
            return 1
        ok = reg.set_freshness(session, slug, seconds)
    elif action == "set-connector":
        ref = str(args["project_ref"])
        if not PROJECT_REF_RE.match(ref):
            print("error: invalid project ref", file=sys.stderr)
            return 1
        ok = reg.set_connector(session, slug, ref)
    elif action == "set-credential-ref":
        problem = validate_reference(str(args["reference"]))
        if problem:
            print(f"error: {problem}", file=sys.stderr)
            return 1
        ok = reg.set_credential_reference(session, slug, str(args["reference"]))
    else:
        print(f"error: unknown registry action {action!r}", file=sys.stderr)
        return 2
    if not ok:
        print(f"error: no such pipeline (or credential row): {slug}", file=sys.stderr)
        return 1
    out(f"{action}: ok")
    return 0


def execute(session_factory: Callable[[], Session], action: str, args: dict[str, object]) -> int:
    with session_factory() as session, session.begin():
        return run(session, action, args)
