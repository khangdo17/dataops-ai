"""Zero-network guard for intelligence-plane unit tests (python-level sockets only loopback)."""

from __future__ import annotations

import socket

import pytest

_REAL_CONNECT = socket.socket.connect


def _guarded_connect(self, address):  # pragma: no cover - only fires on a violation
    host = address[0] if isinstance(address, tuple) else address
    if isinstance(host, str) and host not in ("127.0.0.1", "::1", "localhost") and "/" not in host:
        raise AssertionError(f"network access attempted in a no-network test: {address!r}")
    return _REAL_CONNECT(self, address)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
