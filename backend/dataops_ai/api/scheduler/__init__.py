"""In-process scheduler (local mode only). See docs/adr/0007-scheduler-execution-modes.md."""

from dataops_ai.api.scheduler.local import build_scheduler, maybe_start_scheduler

__all__ = ["build_scheduler", "maybe_start_scheduler"]
