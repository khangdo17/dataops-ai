"""Execution context handed to every job: everything a job needs, nothing global."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.api.config import DatabaseSettings


@dataclass
class JobContext:
    session_factory: sessionmaker[Session]
    lock_engine: Engine
    settings: DatabaseSettings
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    # Returns a Connector; None -> chosen from settings.connector_mode (fixture by default).
    connector_factory: Callable[[], Any] | None = field(default=None)
