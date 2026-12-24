"""In-memory login throttling per 15 min: 5 failures per (email, client IP), 20 per client IP.

Keying on the client means one caller cannot lock another out of an account, provided the client
address is real (see api/client_ip.py).

Single-process only, which matches the MVP deployment constraint (SYSTEM_DESIGN.md section 14).
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable

MAX_FAILURES = 5
MAX_FAILURES_PER_IP = 20
MAX_KEYS = 10_000
WINDOW_SECONDS = 15 * 60


class LoginThrottle:
    def __init__(
        self,
        max_failures: int = MAX_FAILURES,
        window_seconds: float = WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max = max_failures
        self._window = window_seconds
        self._clock = clock
        self._failures: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def key(email: str, ip: str | None) -> tuple[str, str]:
        return (email.strip().lower(), ip or "unknown")

    def _prune(self, q: deque[float], now: float) -> None:
        while q and now - q[0] >= self._window:
            q.popleft()

    def retry_after(self, key: tuple[str, str]) -> int:
        """Seconds until another attempt is allowed; 0 if not blocked."""
        with self._lock:
            now = self._clock()
            q = self._failures.get(key)
            if q is None:
                return 0
            self._prune(q, now)
            if not q:
                del self._failures[key]
                return 0
            if len(q) >= self._max:
                return max(1, math.ceil(self._window - (now - q[0])))
            return 0

    def record_failure(self, key: tuple[str, str]) -> None:
        with self._lock:
            now = self._clock()
            q = self._failures.setdefault(key, deque())
            while len(self._failures) > MAX_KEYS:  # bounded memory: forget the oldest key
                del self._failures[next(iter(self._failures))]
            self._prune(q, now)
            q.append(now)

    def reset(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._failures.pop(key, None)
