"""Cached aggregate stats from KeyAuth.

The stats endpoint aggregates every user variable, which is slow and quota-
heavy upstream, so it is served from cache. Three tiers: fresh (served
directly), stale-but-acceptable (served while a refresh runs in the
background), and too old (the caller decides how to degrade).
"""
from __future__ import annotations

import asyncio
import time
import urllib.parse
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

log = get_logger(__name__)


class KeyAuthStatsCache:
    def __init__(self, settings: Settings, http: httpx.AsyncClient):
        self._settings = settings
        self._http = http
        # Created here rather than at module import, so they bind to the
        # running loop instead of whichever loop happened to import first.
        self._cache_lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._value: dict[str, Any] | None = None
        self._ts: float = 0.0
        self._last_error: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self._settings.keyauth_api_url and self._settings.keyauth_seller_key)

    @property
    def value(self) -> dict[str, Any] | None:
        return self._value

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def is_fresh(self) -> bool:
        return (time.time() - self._ts) <= self._settings.keyauth_cache_ttl_seconds

    def is_stale_ok(self) -> bool:
        return (time.time() - self._ts) <= self._settings.keyauth_stale_max_seconds

    async def _fetch_json(self, url: str) -> dict[str, Any]:
        r = await self._http.get(url)
        r.raise_for_status()
        return r.json()

    async def build_snapshot(self) -> dict[str, Any]:
        if not self.configured:
            raise RuntimeError("KeyAuth not configured")

        url = (
            f"{self._settings.keyauth_api_url}?"
            + urllib.parse.urlencode(
                {
                    "sellerkey": self._settings.keyauth_seller_key,
                    "type": "fetchalluservars",
                }
            )
        )
        resp = await self._fetch_json(url)

        users: set[str] = set()
        totals = {
            "USER_GOLD": 0,
            "USER_ELIXIR": 0,
            "USER_WALL": 0,
            "USER_RUNTIME": 0,
        }

        if resp.get("success"):
            for var in resp.get("vars") or []:
                name = var.get("name")
                if name in totals:
                    try:
                        totals[name] += int(var.get("data") or 0)
                    except (TypeError, ValueError):
                        # One malformed row must not void the whole snapshot.
                        continue
                users.add(var.get("user"))

        return {
            "total_gold": totals["USER_GOLD"],
            "total_elixir": totals["USER_ELIXIR"],
            "total_wall": totals["USER_WALL"],
            "total_runtime_seconds": totals["USER_RUNTIME"],
            "total_users": len(users),
            "fetched_at_unix": int(time.time()),
        }

    async def refresh(self, force: bool = False) -> None:
        """Rebuild the snapshot. A refresh already in flight is not duplicated
        unless forced."""
        if self._refresh_lock.locked() and not force:
            return
        async with self._refresh_lock:
            try:
                snapshot = await self.build_snapshot()
                async with self._cache_lock:
                    self._value = snapshot
                    self._ts = time.time()
                    self._last_error = None
            except Exception as e:  # noqa: BLE001
                log.error("keyauth cache refresh failed", extra={"extra": {"error": str(e)}})
                async with self._cache_lock:
                    self._last_error = str(e)
