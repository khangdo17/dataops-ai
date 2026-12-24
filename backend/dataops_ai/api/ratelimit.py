"""In-memory per-client rate limit and request body cap (pure ASGI).

Single process by design (SYSTEM_DESIGN.md section 14). This bounds what one client can cost; it is
not DDoS protection. ``/healthz`` is exempt so platform health checks are never refused.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable

from starlette.types import ASGIApp, Receive, Scope, Send

from dataops_ai.api.client_ip import client_key
from dataops_ai.api.errors import error_body

WINDOW_SECONDS = 60.0
MAX_BODY_BYTES = 64 * 1024
MAX_TRACKED_CLIENTS = 5000
_AUTH_PATHS = ("/api/v1/auth/login", "/api/v1/auth/refresh")


class SlidingWindow:
    """At most ``limit`` hits per key per minute; memory is bounded by evicting the oldest key."""

    def __init__(self, limit: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self._clock = clock
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def hit(self, key: str) -> int:
        """Record a hit. Returns 0 if allowed, else the seconds to wait."""
        if self.limit <= 0:
            return 0
        with self._lock:
            now = self._clock()
            q = self._hits.pop(key, None) or deque()
            self._hits[key] = q
            while len(self._hits) > MAX_TRACKED_CLIENTS:
                self._hits.popitem(last=False)
            while q and now - q[0] >= WINDOW_SECONDS:
                q.popleft()
            if len(q) >= self.limit:
                return max(1, math.ceil(WINDOW_SECONDS - (now - q[0])))
            q.append(now)
            return 0


class RateLimitMiddleware:
    def __init__(
        self, app: ASGIApp, *, per_minute: int, auth_per_minute: int, trusted_header: str
    ) -> None:
        self.app = app
        self.general = SlidingWindow(per_minute)
        self.auth = SlidingWindow(auth_per_minute)
        self.trusted_header = trusted_header

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == "/healthz" or scope["method"] == "OPTIONS":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        length = headers.get(b"content-length", b"0")
        if b"transfer-encoding" in headers:
            await _reject(scope, send, 411, "LENGTH_REQUIRED", "Send a Content-Length header.")
            return
        if not length.isdigit() or int(length) > MAX_BODY_BYTES:
            await _reject(scope, send, 413, "PAYLOAD_TOO_LARGE", "Request body is too large.")
            return
        key = client_key(scope, self.trusted_header)
        wait = self.general.hit(key)
        if not wait and scope["path"] in _AUTH_PATHS:
            wait = self.auth.hit(key)
        if wait:
            await _reject(scope, send, 429, "RATE_LIMITED", "Too many requests.", wait)
            return
        await self.app(scope, receive, send)


async def _reject(
    scope: Scope, send: Send, status: int, code: str, message: str, retry_after: int = 0
) -> None:
    rid = scope.get("state", {}).get("request_id")
    body = json.dumps(error_body(code, message, rid)).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    if retry_after:
        headers.append((b"retry-after", str(retry_after).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
