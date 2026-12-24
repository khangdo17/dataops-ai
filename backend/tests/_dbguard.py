"""Refuse to run the test suite against a database that holds live-evaluation evidence.

Tests create throwaway schemas, but a test (or a mistaken URL) must never be able to touch the
spending ledger of a real evaluation. Point ``DATABASE_URL`` at a separate database (for example
``dataops_test``); this guard fails the session if the target holds paid-provider usage rows or a
live evaluation run in its ``public`` schema.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection


def evidence_present(conn: Connection) -> str | None:
    """A reason string when ``conn`` points at a database that holds evaluation evidence."""
    have = {
        r[0]
        for r in conn.execute(
            text(
                "select table_name from information_schema.tables "
                "where table_schema = 'public' and table_name in ('llm_usage', 'eval_run')"
            )
        )
    }
    if "llm_usage" in have:
        n = conn.execute(
            text("select count(*) from public.llm_usage where provider <> 'offline'")
        ).scalar_one()
        if n:
            return f"public.llm_usage holds {n} paid-provider row(s)"
    if "eval_run" in have:
        n = conn.execute(
            text("select count(*) from public.eval_run where kind = 'live'")
        ).scalar_one()
        if n:
            return f"public.eval_run holds {n} live evaluation run(s)"
    return None
