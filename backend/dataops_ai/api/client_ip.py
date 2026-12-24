"""Who is calling? Used for login throttling and rate limiting.

No forwarded header is believed unless ``CLIENT_IP_HEADER`` names it. Set it only to a header the
hosting edge writes itself and overwrites when a client sends it (Render: ``cf-connecting-ip``,
because all inbound traffic passes through Cloudflare). ``X-Forwarded-For`` is appended to, not
replaced, so it is never read.
"""

from __future__ import annotations

import ipaddress

from starlette.types import Scope


def client_key(scope: Scope, trusted_header: str) -> str:
    """Normalized client address; IPv6 is grouped by /64 so one host cannot rotate through it."""
    peer = scope["client"][0] if scope.get("client") else "unknown"
    if not trusted_header:
        return _normalize(peer) or peer
    wanted = trusted_header.lower().encode("latin-1")
    values = [v.decode("latin-1") for n, v in scope["headers"] if n == wanted]
    # A repeated header is ambiguous: fall back to the socket peer.
    header = _normalize(values[0]) if len(values) == 1 else None
    return header or _normalize(peer) or peer


def _normalize(value: str) -> str | None:
    try:
        ip = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)
