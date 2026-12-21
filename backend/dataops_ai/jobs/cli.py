"""`python -m dataops_ai.cli jobs list|run NAME [--manual]`.

Exit codes: 0 ok (or skipped because another run holds the lock), 1 job failed,
2 refused (wrong SCHEDULER_MODE / unknown job / missing DB config).
"""

from __future__ import annotations

import sys

from dataops_ai.api.config import DatabaseSettings
from dataops_ai.data_plane.db import make_engine, make_session_factory
from dataops_ai.jobs.registry import JOBS
from dataops_ai.jobs.runner import run_job


def refusal_reason(mode: str, manual: bool) -> str | None:
    """Mutually exclusive scheduler ownership: an unattended invocation is only valid in
    external mode. Operators may override explicitly with --manual (still lock-protected)."""
    if manual or mode == "external":
        return None
    return (
        f"SCHEDULER_MODE is '{mode}', not 'external'; refusing an unattended run so only one "
        "scheduler owns the jobs. Use --manual for a deliberate one-off."
    )


def jobs_command(action: str, name: str | None, manual: bool) -> int:
    if action == "list":
        for spec in JOBS.values():
            print(f"{spec.name}\tevery {spec.interval_minutes} min\t{spec.description}")
        return 0
    cfg = DatabaseSettings()
    reason = refusal_reason(cfg.scheduler_mode, manual)
    if reason:
        print(f"refused: {reason}", file=sys.stderr)
        return 2
    if name not in JOBS:
        print(f"refused: unknown job '{name}' (see `jobs list`)", file=sys.stderr)
        return 2
    url = cfg.database_url
    if not url:
        print("refused: DATABASE_URL is not set", file=sys.stderr)
        return 2
    lock_engine = make_engine(cfg.database_url_direct or url)
    result = run_job(name, lock_engine, make_session_factory(make_engine(url)))
    print(f"job {result.name}: {result.status} {result.detail or ''}".rstrip())
    return 1 if result.status == "failed" else 0
