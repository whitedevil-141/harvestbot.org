"""FastAPI application entry point."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.container import build_payment_container, shutdown_payment_container
from app.core.concurrency import configure_executor, shutdown_executor
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.core.rate_limit import RateLimitMiddleware
from app.db.base import Base
from app.db.session import create_engine, create_sessionmaker
from app.integrations.discord_guild import DiscordGuild
from app.integrations.notifications import DiscordNotifier, drain
from app.modules.resellers.attribution import sync_forever
from app.modules.settings.service import sync_pricing_mode
from app.routing import include_legacy_aliases, include_routers

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    started = time.perf_counter()
    log.info("starting", extra={"extra": {"env": settings.environment}})

    problems = settings.config_problems()
    for problem in problems:
        log.warning("config", extra={"extra": {"problem": problem}})
    # Fail fast only where a half-configured service would take real money
    # without being able to deliver, or leave the admin surface unusable.
    if (
        problems
        and settings.environment == "prod"
        and any(not p.startswith(("CMC_API_KEY", "PAYMENT_APP_SECRET")) for p in problems)
    ):
        raise RuntimeError(f"configuration incomplete: {problems}")

    # Blocking provider calls (Binance, KeyAuth) run in threads; see
    # app/core/concurrency.py for why the default executor is too small.
    configure_executor()

    app.state.engine = None
    app.state.sessionmaker = None
    app.state.payments = None
    app.state.notifier = None
    app.state.notifier_http = None
    app.state.guild = None
    app.state.guild_http = None
    referral_sync: asyncio.Task | None = None

    if settings.discord_guild_configured:
        app.state.guild_http = httpx.AsyncClient(timeout=10.0)
        app.state.guild = DiscordGuild(settings, app.state.guild_http)

    if settings.database_url:
        engine = create_engine(settings)
        app.state.engine = engine
        app.state.sessionmaker = create_sessionmaker(engine)
        if settings.async_database_url.startswith("sqlite"):
            # Dev/test convenience only. Postgres schema is Alembic's job.
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        else:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))  # fail at boot, not first request
        await sync_pricing_mode(app.state.sessionmaker, force=True)

        if settings.payments_active:
            app.state.payments = await build_payment_container(settings, app.state.sessionmaker, app.state.guild)
            app.state.notifier = app.state.payments.notifier
        if app.state.guild is not None and settings.reseller_sync_seconds > 0:
            referral_sync = asyncio.create_task(
                sync_forever(app.state.sessionmaker, app.state.guild, settings.reseller_sync_seconds)
            )
    else:
        log.warning("DATABASE_URL not set: admin and payment routes will answer 503")

    if app.state.payments is None:
        log.info("payments inactive: payment routes answer 503")

    # Admin activity goes to Discord whenever a webhook is configured, even if the
    # payment gateway is switched off.
    if app.state.notifier is None and settings.discord_webhook_url:
        app.state.notifier_http = httpx.AsyncClient(timeout=10.0)
        app.state.notifier = DiscordNotifier(settings, app.state.notifier_http)
    log.info("discord logging %s", "on" if app.state.notifier and app.state.notifier.configured else "off")

    log.info("startup complete", extra={"extra": {"seconds": round(time.perf_counter() - started, 2)}})
    try:
        yield
    finally:
        log.info("shutting down")
        if referral_sync is not None:
            referral_sync.cancel()
            await asyncio.gather(referral_sync, return_exceptions=True)
        if app.state.payments is not None:
            await shutdown_payment_container(app.state.payments)
        await drain()
        if app.state.notifier_http is not None:
            await app.state.notifier_http.aclose()
        if app.state.guild_http is not None:
            await app.state.guild_http.aclose()
        if app.state.engine is not None:
            await app.state.engine.dispose()
        shutdown_executor()


def _configure_cors(app: FastAPI, settings: Settings) -> None:
    """Credentialed CORS for an explicit origin list only.

    A wildcard origin cannot carry cookies, so `*` is not offered: the admin
    session is a cookie.
    """
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-App-Secret", "Authorization"],
        expose_headers=["Content-Disposition", "X-Row-Count", "Retry-After"],
        max_age=600,
    )


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="2.0.0",
        description="HarvestBot storefront and admin API.",
        lifespan=lifespan,
    )

    # Starlette applies middleware in reverse registration order (last = outermost).
    # The limiter is registered first so CORS wraps it: a 429 then still carries
    # CORS headers and the browser shows the 429 body instead of a CORS failure.
    app.add_middleware(RateLimitMiddleware, settings=settings)
    _configure_cors(app, settings)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        log.error(
            "unhandled error",
            extra={"extra": {"path": request.url.path, "error": str(exc)}},
        )
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    include_routers(app)
    include_legacy_aliases(app)

    @app.get("/")
    async def root() -> dict:
        """Stays a 200 JSON body: uptime monitors and the rate limiter's "root"
        bucket already target this path, and a redirect would change its status."""
        return {"message": "HarvestBot API"}

    return app


app = create_app()
