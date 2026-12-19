"""Request helpers shared by the rate limiter and auth."""

from __future__ import annotations

from starlette.requests import Request


def client_ip(request: Request) -> str:
    """The caller's address: the socket peer, nothing a client can send.

    X-Forwarded-For is deliberately NOT read here. The first entry is whatever
    the client put there (proxies append to the list rather than replace it), so
    keying a limiter on it lets an attacker mint a fresh "IP" per request and
    walk straight past every limit.

    Behind a reverse proxy, let uvicorn rewrite ``request.client`` instead: run it
    with ``--proxy-headers`` and set FORWARDED_ALLOW_IPS to the proxy's address.
    Uvicorn then only honours the header when the TCP peer is that proxy, and
    takes the right-most entry the proxy itself appended.
    """
    return (request.client.host if request.client else "unknown")[:64]
