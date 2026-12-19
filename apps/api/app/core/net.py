"""Request helpers shared by the rate limiter and auth."""
from __future__ import annotations

from starlette.requests import Request


def client_ip(request: Request) -> str:
    """The caller's address.

    X-Forwarded-For is trusted, which assumes a reverse proxy that overwrites
    it. Exposed directly the header is spoofable, which would let an attacker
    dodge the per-IP limits; deploy behind a proxy that sets it.
    """
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]
