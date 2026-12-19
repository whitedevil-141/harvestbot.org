"""Composition root for the payment collaborators.

Built once at startup and stored on `app.state`; routes receive it through
`get_payments`. When payments are switched off (or unconfigured) the container
is None and the payment routes answer 503 -- a truthful "not configured" rather
than a 500 from deep inside a half-built client.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx
from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.binance import BinanceClient
from app.integrations.keyauth import KeyAuthClient
from app.integrations.keyauth_cache import KeyAuthStatsCache
from app.integrations.notifications import DiscordNotifier
from app.integrations.paypal_imap import PayPalMailbox

log = get_logger(__name__)


@dataclass
class PaymentContainer:
    http_sync: httpx.Client
    http_async: httpx.AsyncClient
    sessionmaker: async_sessionmaker[AsyncSession]
    binance: BinanceClient
    keyauth: KeyAuthClient
    keyauth_cache: KeyAuthStatsCache
    notifier: DiscordNotifier
    verify_semaphore: asyncio.Semaphore
    warmup_task: asyncio.Task | None = None


async def build_payment_container(
    settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> PaymentContainer:
    # One pool each, shared by every payment collaborator.
    http_sync = httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0))
    http_async = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.keyauth_refresh_timeout_seconds, connect=2.0)
    )
    paypal = PayPalMailbox(
        server=settings.imap_server, user=settings.email_user, password=settings.email_pass
    )
    cache = KeyAuthStatsCache(settings, http_async)

    container = PaymentContainer(
        http_sync=http_sync,
        http_async=http_async,
        sessionmaker=sessionmaker,
        binance=BinanceClient(settings, http=http_sync, paypal=paypal),
        keyauth=KeyAuthClient(settings, http_sync),
        keyauth_cache=cache,
        notifier=DiscordNotifier(settings, http_async),
        # Built here, not at import, so it binds to the running loop.
        verify_semaphore=asyncio.Semaphore(settings.verify_concurrency_limit),
    )
    # Warm the stats cache in the background: awaiting it would let a KeyAuth
    # outage stop the whole app from booting. The handle is retained so the task
    # is not garbage-collected mid-flight.
    container.warmup_task = asyncio.create_task(cache.refresh(force=True))
    return container


async def shutdown_payment_container(payments: PaymentContainer) -> None:
    task = payments.warmup_task
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    await payments.http_async.aclose()
    await asyncio.to_thread(payments.http_sync.close)


def get_payments(request: Request) -> PaymentContainer:
    """The payment collaborators, or 503 when payments are switched off."""
    payments = getattr(request.app.state, "payments", None)
    if payments is None:
        raise HTTPException(503, "Payment backend unavailable")
    return payments
