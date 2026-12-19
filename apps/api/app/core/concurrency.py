"""Offloading blocking work off the event loop."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

# Every payment operation (Supabase, Binance, KeyAuth, IMAP) is blocking and
# reaches the event loop through a thread. asyncio's default executor caps at
# min(32, cpu_count + 4) — six threads on a 2-core VPS — while verify
# concurrency alone is 20, each making several sequential calls. Left at the
# default, requests queue behind ten-second Binance calls.
DEFAULT_MAX_WORKERS = 48

_executor: ThreadPoolExecutor | None = None


def configure_executor(max_workers: int = DEFAULT_MAX_WORKERS) -> ThreadPoolExecutor:
    """Install a shared executor. Called once from the lifespan."""
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="blocking"
        )
        asyncio.get_running_loop().set_default_executor(_executor)
    return _executor


def shutdown_executor() -> None:
    global _executor
    if _executor is not None:
        _executor.shutdown(wait=False)
        _executor = None


async def run_blocking(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a blocking callable without stalling the event loop."""
    return await asyncio.to_thread(fn, *args, **kwargs)
