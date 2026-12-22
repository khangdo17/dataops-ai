"""Durable, bounded execution: worker pool, leases, orphan reconciliation.

Rows are the queue: workers claim ``pending`` investigations with ``FOR UPDATE SKIP LOCKED``,
take a lease and heartbeat it between phases. A ``running`` row whose lease expired (worker died,
instance slept) is closed as ``failed`` / ``ORPHANED`` and its reserved ledger rows become
``uncertain`` (stay charged). Single-process by design (SYSTEM_DESIGN 14). At-least-once: after a
crash a *new* investigation may be requested; the old LLM call may or may not have been billed,
which the ledger accounts for conservatively. No exactly-once claim.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.intelligence_plane.budget import ledger
from dataops_ai.intelligence_plane.investigation.machine import Deps, run_investigation
from dataops_ai.intelligence_plane.providers.factory import make_embedder, make_llm
from dataops_ai.intelligence_plane.providers.protocols import Embedder, LLMClient
from dataops_ai.intelligence_plane.settings import IntelSettings

log = logging.getLogger("dataops_ai.intelligence")
POLL_SECONDS = 2.0
RECONCILE_EVERY_SECONDS = 30.0


def _utcnow() -> datetime:
    return datetime.now(UTC)


class IntelligenceRuntime:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: IntelSettings,
        *,
        clock: Callable[[], datetime] | None = None,
        llm: LLMClient | None = None,
        embedder: Embedder | None = None,
        include_synthetic: bool = False,
    ) -> None:
        self._sf = session_factory
        self._settings = settings
        self._clock = clock or _utcnow
        self._llm, self._embedder = llm, embedder
        self._include_synthetic = include_synthetic
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def _deps(self) -> Deps:
        llm = self._llm or make_llm(self._settings)
        emb = self._embedder if self._embedder is not None else make_embedder(self._settings)
        return Deps(self._sf, self._settings, llm, emb, self._clock, self._include_synthetic)

    # ----------------------------------------------------------------- lifecycle
    def start(self) -> None:
        """Start the bounded worker pool (no-op when the plane is disabled or already started)."""
        if not self._settings.intelligence_enabled or self._threads:
            return
        self._stop.clear()
        self.reconcile()
        for n in range(self._settings.intel_workers):
            t = threading.Thread(target=self._loop, name=f"intel-worker-{n}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout)
        self._threads.clear()

    def notify(self) -> None:
        """Call after committing a newly created pending row."""
        self._wake.set()

    # ----------------------------------------------------------------- work
    def _loop(self) -> None:
        last_reconcile = 0.0
        while not self._stop.is_set():
            try:
                if self.run_next():
                    continue
                import time

                if time.monotonic() - last_reconcile > RECONCILE_EVERY_SECONDS:
                    self.reconcile()
                    last_reconcile = time.monotonic()
            except Exception:  # a worker never dies on a bad row
                log.exception("intelligence worker iteration failed")
            self._wake.wait(POLL_SECONDS)
            self._wake.clear()

    def run_next(self) -> bool:
        """Claim and run one pending investigation synchronously. False if none was pending."""
        with self._sf() as s:
            row = repo.claim_next_pending(
                s, now=self._clock(), lease_seconds=self._settings.intel_lease_seconds
            )
            if row is None:
                s.rollback()
                return False
            inv_id = row.id
            s.commit()
        run_investigation(self._deps(), inv_id)
        return True

    def run_pending(self, limit: int = 1000) -> int:
        """Drain pending rows in the calling thread (CLI ``investigation run``, tests)."""
        n = 0
        while n < limit and self.run_next():
            n += 1
        return n

    def reconcile(self, now: datetime | None = None) -> int:
        """Close expired-lease ``running`` rows as failed/ORPHANED; their reservations become
        ``uncertain``. Safe to call at app start, on each POST and from the CLI."""
        at = now or self._clock()
        n = 0
        with self._sf() as s:
            for row in repo.expired_running(s, now=at):
                row.status, row.error_code = "failed", "ORPHANED"
                row.error_detail = "worker lease expired before the investigation finished"
                row.completed_at, row.lease_expires_at = at, None
                ledger.orphan_investigation_usage(s, row.id, now=at)
                n += 1
            s.commit()
        return n
