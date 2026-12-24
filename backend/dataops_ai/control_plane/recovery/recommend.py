"""Deterministic, incident-specific recovery recommendations (advisory only).

Pure function of stored facts: no LLM, no I/O. Simulated pipelines never get a link to a real
repository.
"""

from __future__ import annotations

from dataclasses import dataclass

# Workflow file names verified in the source repositories (docs/API_SPEC.md 4.7).
KNOWN_WORKFLOWS = {"air_quality": "update-air-quality.yml"}

_RETRY = "advisory_retry"
_FINALIZE = "force_finalize_stuck_run"
_WATCH = "acknowledge_and_monitor"

APPLICABLE: dict[str, tuple[str, ...]] = {
    "run_failed": (_RETRY, _WATCH),
    "run_partial_streak": (_RETRY, _WATCH),
    "run_stuck": (_FINALIZE, _RETRY, _WATCH),
    "freshness_sla_breach": (_RETRY, _WATCH),
    "schema_drift": (_WATCH,),
    "connector_unavailable": (_WATCH,),
}

_RATIONALE = {
    ("run_failed", _RETRY): "The run failed. Re-run the workflow and check the affected sources.",
    ("run_partial_streak", _RETRY): (
        "Several runs in a row were partial. Re-run and check the sources that keep failing."
    ),
    ("run_stuck", _FINALIZE): (
        "Close the stuck run in DataOps AI's own records. This does not stop or fix anything "
        "upstream."
    ),
    ("run_stuck", _RETRY): "Cancel the hung job upstream yourself, then re-run it.",
    ("freshness_sla_breach", _RETRY): (
        "No successful run inside the freshness threshold. Trigger a run and confirm it lands."
    ),
    ("schema_drift", _WATCH): (
        "An unrecognised status appeared. A retry will not help: update the normalizer mapping."
    ),
    ("connector_unavailable", _WATCH): (
        "DataOps AI cannot observe the pipeline. This is not evidence that the pipeline failed; "
        "check the collector and its read access."
    ),
}
_DEFAULT_RATIONALE = "Take no action and keep watching the next runs."


@dataclass(frozen=True)
class Recommendation:
    action_type: str
    rationale: str
    deep_link: str | None
    copyable_command: str | None


def _links(slug: str, repo_url: str | None, simulated: bool) -> tuple[str | None, str | None]:
    if simulated or not repo_url:
        return None, None
    repo = repo_url.removesuffix(".git").removesuffix("/")
    name = repo.split("github.com/")[-1]
    workflow = KNOWN_WORKFLOWS.get(slug)
    if workflow:
        return (
            f"{repo}/actions/workflows/{workflow}",
            f"gh workflow run {workflow} --repo {name}",
        )
    return f"{repo}/actions", f"gh workflow list --repo {name}"


def recommend(
    incident_type: str, *, slug: str, repo_url: str | None, simulated: bool
) -> list[Recommendation]:
    link, command = _links(slug, repo_url, simulated)
    out = []
    for action in APPLICABLE.get(incident_type, ()):
        retry = action == _RETRY
        out.append(
            Recommendation(
                action_type=action,
                rationale=_RATIONALE.get((incident_type, action), _DEFAULT_RATIONALE),
                deep_link=link if retry else None,
                copyable_command=command if retry else None,
            )
        )
    return out
