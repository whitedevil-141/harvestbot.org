"""Composition root.

The payment collaborators (Binance, KeyAuth, Supabase, the Discord notifier and
the PayPal mailbox) are built once at startup and stored on app.state, then
handed to routes through these dependency functions. This keeps routes thin and
testable.

This file used to build the AI support bot's singletons as well -- LLM router,
KB service, tool registry, session store, orchestrator. Those went with the bot
to whitedevil-141/harvestbot-chatbot.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx
from fastapi import HTTPException, Request

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.services.payments.binance import BinanceClient
from app.services.payments.keyauth import KeyAuthClient
from app.services.payments.keyauth_cache import KeyAuthStatsCache
from app.services.payments.notifications import DiscordNotifier
from app.services.payments.paypal_imap import PayPalMailbox
from app.services.supabase_db import DataBase

log = get_logger(__name__)


@dataclass
class PaymentContainer:
    """Payment-side collaborators, built once at startup.

    None on the Container when payments are switched off, which is what keeps
    the test suite from constructing a Supabase client against live
    credentials.
    """

    http_sync: httpx.Client
    http_async: httpx.AsyncClient
    db: DataBase
    binance: BinanceClient
    keyauth: KeyAuthClient
    keyauth_cache: KeyAuthStatsCache
    notifier: DiscordNotifier
    verify_semaphore: asyncio.Semaphore
    warmup_task: asyncio.Task | None = None


async def build_payment_container(settings: Settings) -> PaymentContainer:
    from supabase import create_client
    from supabase.lib.client_options import SyncClientOptions

    # One pool each, shared by every payment collaborator.
    http_sync = httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0))
    http_async = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.keyauth_refresh_timeout_seconds, connect=2.0)
    )

    # create_client does blocking setup work.
    # Force HTTP/1.1 — Supabase's infrastructure sometimes terminates HTTP/2
    # connections mid-stream, which manifests as ConnectionTerminated errors.
    _supabase_http = httpx.Client(http2=False, timeout=httpx.Timeout(30.0))
    supabase = await asyncio.to_thread(
        create_client,
        settings.supabase_url,
        settings.supabase_key,
        SyncClientOptions(httpx_client=_supabase_http),
    )

    paypal = PayPalMailbox(
        server=settings.imap_server,
        user=settings.email_user,
        password=settings.email_pass,
    )

    cache = KeyAuthStatsCache(settings, http_async)

    container = PaymentContainer(
        http_sync=http_sync,
        http_async=http_async,
        db=DataBase(supabase),
        binance=BinanceClient(settings, http=http_sync, paypal=paypal),
        keyauth=KeyAuthClient(settings, http_sync),
        keyauth_cache=cache,
        notifier=DiscordNotifier(settings, http_async),
        # Constructed here rather than at import, so it binds to the running
        # loop.
        verify_semaphore=asyncio.Semaphore(settings.verify_concurrency_limit),
    )

    # Warm the stats cache in the background. Awaiting it would let a KeyAuth
    # outage stop the whole app — chat and dashboard included — from booting.
    # The handle is retained so the task is not garbage-collected mid-flight.
    container.warmup_task = asyncio.create_task(cache.refresh(force=True))

    return container


async def shutdown_payment_container(payments: PaymentContainer) -> None:
    if payments.warmup_task is not None and not payments.warmup_task.done():
        payments.warmup_task.cancel()
        try:
            await payments.warmup_task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    await payments.http_async.aclose()
    await asyncio.to_thread(payments.http_sync.close)
    await asyncio.to_thread(payments.db.supabase.postgrest.session.close)


async def build_container() -> PaymentContainer | None:
    """Build the payment collaborators, or None when payments are switched off.

    None rather than a half-built container: every collaborator here needs a
    live credential, and constructing a Supabase client with a blank key gives
    an object that fails on first use instead of at startup. The routes check
    for None and answer 503, which is a truthful "not configured" rather than a
    500 from deep inside a client.
    """
    settings = get_settings()
    build_start = time.perf_counter()

    if not settings.payments_active:
        log.info("payments disabled: payment routes will return 503")
        return None

    problems = settings.payment_config_problems()
    for problem in problems:
        log.warning("payment config", extra={"extra": {"problem": problem}})

    container = await build_payment_container(settings)
    log.info(
        "container ready",
        extra={"extra": {"seconds": round(time.perf_counter() - build_start, 2)}},
    )
    return container


async def shutdown_container(container: PaymentContainer | None) -> None:
    if container is not None:
        await shutdown_payment_container(container)


def get_payments(request: Request) -> PaymentContainer:
    """The payment collaborators, or 503 when payments are switched off."""
    payments = request.app.state.container
    if payments is None:
        raise HTTPException(503, "Payment backend unavailable")
    return payments
