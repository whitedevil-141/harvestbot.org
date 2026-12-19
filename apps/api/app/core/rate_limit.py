"""Per-client sliding-window rate limiting.

Carried over from the gateway's inline middleware, with three changes:

* Buckets are swept. The original dict grew one entry per (client, bucket)
  forever, on public endpoints — an unbounded leak.
* Clients carrying an X-API-Key are keyed on the key, not the IP, for callers
  that reach this service server-to-server: every end user behind one would
  otherwise share a source address, letting a single caller exhaust the bucket
  for everyone.
* The operator admin paths are exempt rather than falling into the shared
  public bucket.

Paths come from app.core.routes, which knows both the canonical prefix and the
legacy alias for every router. One row per logical route expands to both.

State is per-process, so limits are per-worker and reset on restart. This is
one of several reasons the app runs with a single worker.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import deque
from typing import Deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.core.config import Settings
from app.core.routes import M_GATEWAY, M_SITE, M_SYSTEM, WEBSITE

# Never counted: preflight, the operator admin surface (an operator working
# through verified payments would lock themselves out of a 60/min shared bucket)
# and the docs.
#
# Three prefixes: the operator endpoints at their canonical path and their
# legacy alias, plus /api/admin where the cookie-authenticated login lives.
EXEMPT_PREFIXES = (
    WEBSITE + "/admin",
    "/api/v1/admin",
    "/api/admin",
)
EXEMPT_PATHS = ("/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect", "/favicon.ico")

SWEEP_INTERVAL_SECONDS = 300.0


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], Deque[float]] = {}
        self._last_sweep = time.monotonic()

    def check(self, identity: str, bucket: str, limit: int, window: int) -> int | None:
        """Record a hit. Returns None if allowed, or seconds to wait if not."""
        now = time.time()
        key = (identity, bucket)

        with self._lock:
            self._maybe_sweep(now, window)

            q = self._buckets.get(key)
            if q is None:
                q = deque()
                self._buckets[key] = q

            cutoff = now - window
            while q and q[0] <= cutoff:
                q.popleft()

            if len(q) >= limit:
                return max(int((q[0] + window) - now) + 1, 1)

            q.append(now)
            return None

    def _maybe_sweep(self, now: float, window: int) -> None:
        """Drop buckets with no hits inside the window. Caller holds the lock."""
        monotonic = time.monotonic()
        if (monotonic - self._last_sweep) < SWEEP_INTERVAL_SECONDS:
            return
        self._last_sweep = monotonic

        cutoff = now - window
        empty = [k for k, q in self._buckets.items() if not q or q[-1] <= cutoff]
        for k in empty:
            del self._buckets[k]


def build_route_limits(settings: Settings) -> dict[tuple[str, str], tuple[str, int, int]]:
    """(method, path) -> (bucket name, limit, window).

    One row per logical route; Mount.paths expands each to the path it is
    served at today and the legacy path aliased to it. Matching is exact, so a
    renamed path with no row does not error — it silently falls into the shared
    "public" bucket, a downgrade nobody notices until a real client is
    throttled. Deriving both paths from one row makes that unreachable.

    Old and new paths deliberately share a bucket name: a client hitting both
    during the migration must not get twice the allowance.
    """
    s = settings
    rows = (
        (M_SITE, "POST", "/payments/verify", "verify_payment", s.verify_rl_max_requests, s.verify_rl_window_seconds),
        (M_SITE, "POST", "/payments/USDTtoLTC", "convert_usdt_ltc", s.convert_rl_max_requests, s.convert_rl_window_seconds),
        (M_SITE, "GET", "/stats", "stats", s.stats_rl_max_requests, s.stats_rl_window_seconds),
        (M_SITE, "GET", "/vars/resources", "vars_resources", s.vars_rl_max_requests, s.vars_rl_window_seconds),
        (M_GATEWAY, "GET", "/auth/discord/login", "discord_login", s.discord_login_rl_max_requests, s.discord_login_rl_window_seconds),
        (M_GATEWAY, "GET", "/auth/discord/callback", "discord_callback", s.discord_callback_rl_max_requests, s.discord_callback_rl_window_seconds),
        (M_GATEWAY, "POST", "/payment/webhook", "payment_webhook", s.webhook_rl_max_requests, s.webhook_rl_window_seconds),
        (M_SYSTEM, "GET", "/health", "health", s.health_rl_max_requests, s.health_rl_window_seconds),
    )

    limits = {
        (method, path): (bucket, max_requests, window)
        for mount, method, suffix, bucket, max_requests, window in rows
        for path in mount.paths(suffix)
    }
    # In no group and not aliased.
    limits[("GET", "/")] = ("root", s.root_rl_max_requests, s.root_rl_window_seconds)
    return limits


def client_identity(request: Request) -> str:
    """Bucket key for a request.

    X-Forwarded-For is trusted unconditionally, which assumes a reverse proxy
    that overwrites it. Exposed directly, the header is trivially spoofable to
    defeat limiting entirely.
    """
    api_key = request.headers.get("x-api-key")
    if api_key:
        return "k:" + hashlib.sha256(api_key.encode()).hexdigest()[:16]

    xff = request.headers.get("x-forwarded-for")
    if xff:
        return "ip:" + xff.split(",")[0].strip()
    return "ip:" + (request.client.host if request.client else "unknown")


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings: Settings):
        super().__init__(app)
        self._settings = settings
        self._limiter = SlidingWindowLimiter()
        self._route_limits = build_route_limits(settings)

    async def dispatch(self, request: Request, call_next) -> Response:
        if not self._settings.rate_limit_enabled:
            return await call_next(request)

        path = request.url.path

        if request.method == "OPTIONS":
            return await call_next(request)
        if path in EXEMPT_PATHS or path.startswith(EXEMPT_PREFIXES):
            return await call_next(request)

        identity = client_identity(request)

        limit = self._route_limits.get((request.method, path))
        if limit is not None:
            bucket, max_requests, window = limit
        else:
            bucket, max_requests, window = (
                "public",
                self._settings.rate_limit_max_requests,
                self._settings.rate_limit_window_seconds,
            )

        retry_after = self._limiter.check(identity, bucket, max_requests, window)
        if retry_after is not None:
            # Response shape is load-bearing: the site's JS parses these keys.
            return JSONResponse(
                status_code=429,
                content={
                    "error": "rate_limit_exceeded",
                    "message": "Too many requests. Please wait before retrying.",
                    "retry_after": retry_after,
                },
                headers={"Retry-After": str(retry_after)},
            )

        return await call_next(request)
