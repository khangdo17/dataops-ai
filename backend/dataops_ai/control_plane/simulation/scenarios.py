"""The six synthetic failure scenarios. Deterministic offsets from the injected clock."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Template:
    display_name: str
    interval_seconds: int
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    description: str
    incident_type: str


# Source keys mirror the two observed pipelines; no data comes from them.
TEMPLATES = {
    "air_quality": Template(
        "Air Quality Monitoring Platform", 3600, ("google_aq", "open_meteo_cams")
    ),
    "market_pulse": Template("Vietnam Market Pulse", 900, ("crypto", "fx", "gold", "stocks")),
}

SCENARIOS = {
    s.key: s
    for s in (
        Scenario(
            "pipeline_failure",
            "Pipeline failure",
            "The latest run fails because one source returns errors.",
            "run_failed",
        ),
        Scenario(
            "stuck_run",
            "Stuck pipeline run",
            "A run starts and never reaches a terminal state.",
            "run_stuck",
        ),
        Scenario(
            "partial_failure_streak",
            "Partial failure",
            "Three runs in a row succeed only partly.",
            "run_partial_streak",
        ),
        Scenario(
            "freshness_sla_breach",
            "Freshness SLA breach",
            "Runs stop arriving and the data goes stale.",
            "freshness_sla_breach",
        ),
        Scenario(
            "schema_drift",
            "Schema drift",
            "The pipeline reports a run status DataOps AI does not recognise.",
            "schema_drift",
        ),
        Scenario(
            "connector_unavailable",
            "Connector unavailable",
            "DataOps AI repeatedly fails to read the pipeline's metadata.",
            "connector_unavailable",
        ),
    )
}
