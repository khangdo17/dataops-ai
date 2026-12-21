"""``detect-incidents`` job (Phase 3). Reads only the local database; never imports collectors.

Honors COLLECTION_ENABLED (no-op when false). A failure on one pipeline is isolated and the
job reports failed after all pipelines were attempted. Idempotent, at-least-once.
"""

from __future__ import annotations

from dataops_ai.control_plane.detection.runner import run_detection
from dataops_ai.jobs.context import JobContext


class DetectionFailed(RuntimeError):
    """Raised after all pipelines were attempted if any failed unexpectedly."""


def detect_incidents(ctx: JobContext) -> dict[str, int]:
    if not ctx.settings.collection_enabled:
        return {"skipped_disabled": 1}
    summary = run_detection(ctx.session_factory, ctx.now)
    if summary.pipelines_failed:
        raise DetectionFailed(f"{summary.pipelines_failed} pipeline(s) failed")
    return summary.as_detail()
