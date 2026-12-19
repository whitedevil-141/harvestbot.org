"""Aggregate bot stats, served from the KeyAuth cache.

Both endpoints share the same cache-serving policy: serve fresh, serve stale
while refreshing in the background, and fail only once the data is older than
the stale ceiling.
"""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException, Response

from app.container import PaymentContainer, get_payments
from app.core.logging import get_logger
from app.integrations.keyauth_cache import KeyAuthStatsCache
from app.modules.payments.schemas import GlobalResourcesOut
from app.modules.stats.guard import require_app_secret

log = get_logger(__name__)

router = APIRouter(tags=["stats"])

# Background refresh handles, held so the tasks are not garbage-collected
# mid-flight. The original discarded them.
_refresh_tasks: set[asyncio.Task] = set()


def _spawn_refresh(cache: KeyAuthStatsCache) -> None:
    task = asyncio.create_task(cache.refresh())
    _refresh_tasks.add(task)
    task.add_done_callback(_refresh_tasks.discard)


async def _serve_cache(cache: KeyAuthStatsCache, response: Response) -> dict:
    """Return a usable snapshot or raise, setting cache-status headers."""
    if cache.value is None:
        await cache.refresh(force=True)
        if cache.value is None:
            raise HTTPException(502, "KeyAuth provider error")

    fresh = cache.is_fresh()
    if not fresh:
        _spawn_refresh(cache)

    snapshot = cache.value
    response.headers["X-Cache"] = "HIT" if fresh else "STALE"
    response.headers["X-Cache-Age"] = str(
        int(time.time() - snapshot.get("fetched_at_unix", 0))
    )
    if cache.last_error:
        response.headers["X-Cache-Last-Error"] = cache.last_error[:200]

    if not cache.is_stale_ok():
        raise HTTPException(502, "KeyAuth provider error")

    return snapshot


def abbr_number(n: int) -> str:
    num = int(n or 0)
    abs_num = abs(num)

    def fmt(v: float) -> str:
        s = f"{v:.1f}"
        return s[:-2] if s.endswith(".0") else s

    if abs_num >= 1_000_000_000:
        return f"{fmt(num / 1_000_000_000)}B"
    if abs_num >= 1_000_000:
        return f"{fmt(num / 1_000_000)}M"
    if abs_num >= 1_000:
        return f"{fmt(num / 1_000)}K"
    return str(num)


def format_runtime(seconds: int) -> str:
    return f"{max(0, int(seconds or 0)) // 3600}h"


@router.get("/stats")
async def bot_stats(
    response: Response,
    payments: PaymentContainer = Depends(get_payments),
) -> dict:
    snapshot = await _serve_cache(payments.keyauth_cache, response)
    return {
        "total_gold": abbr_number(snapshot["total_gold"]),
        "total_elixir": abbr_number(snapshot["total_elixir"]),
        "total_wall": abbr_number(snapshot["total_wall"]),
        "total_runtime": format_runtime(snapshot["total_runtime_seconds"]),
        "total_users": abbr_number(snapshot["total_users"]),
    }


@router.get(
    "/vars/resources",
    response_model=GlobalResourcesOut,
    dependencies=[Depends(require_app_secret)],
)
async def get_global_vars(
    response: Response,
    payments: PaymentContainer = Depends(get_payments),
) -> GlobalResourcesOut:
    snapshot = await _serve_cache(payments.keyauth_cache, response)
    return GlobalResourcesOut(
        total_gold=int(snapshot["total_gold"]),
        total_elixir=int(snapshot["total_elixir"]),
        total_wall=int(snapshot["total_wall"]),
        total_runtime_seconds=int(snapshot["total_runtime_seconds"]),
        total_users=int(snapshot["total_users"]),
    )
