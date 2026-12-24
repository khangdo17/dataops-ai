"""Container start-up steps in one interpreter.

Each separate ``python -m`` call pays the full import cost again, which is minutes on a 0.1 CPU
instance. The steps and their order are unchanged: migrate, bootstrap admin, seed the registry and
optionally index the knowledge base. Any failure stops the container.
"""

from __future__ import annotations

import os

from alembic import command

from dataops_ai.cli import main as cli
from dataops_ai.data_plane.db import normalize_url
from dataops_ai.data_plane.migration_runner import alembic_config


def run() -> int:
    # Migrations use the unpooled URL when one is given (session-level features need it).
    url = os.environ.get("DATABASE_URL_DIRECT") or os.environ["DATABASE_URL"]
    command.upgrade(alembic_config(normalize_url(url)), "head")
    steps = [["bootstrap-admin"], ["registry", "seed"]]
    # Opt-in: the offline embedder would replace any paid vectors already stored.
    if os.environ.get("KB_INDEX_ON_START", "false") == "true":
        steps.append(["kb", "index", "--offline"])
    for step in steps:
        if code := cli(step):
            return code
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
