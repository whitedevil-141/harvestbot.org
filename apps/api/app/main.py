"""FastAPI application entry point."""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.admin_auth.endpoints.auth import router as admin_auth_router
from app.api.deps import build_container, shutdown_container
from app.api.system import router as system_router
from app.api.website import MOUNTS as WEBSITE_MOUNTS, website_router
from app.core.concurrency import configure_executor, shutdown_executor
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.core.rate_limit import RateLimitMiddleware
from app.core.routes import WEBSITE, M_SYSTEM
from app.services.payments.binance import BINANCE_BASE

log = get_logger(__name__)

# Every router that also answers at the prefix it used to live at. See
# app/core/routes.py for who still calls those paths and why the aliases are
# not optional.
_LEGACY_MOUNTS = WEBSITE_MOUNTS + ((system_router, M_SYSTEM),)


def _include_legacy_aliases(app: FastAPI) -> None:
    """Serve every router a second time at its pre-split prefix.

    Registering the same APIRouter twice is safe: include_router copies each
    route, the endpoint function and its dependencies are shared by identity,
    and FastAPI derives unique_id from name+path+method, so the two copies get
    distinct operation ids without a generate_unique_id_function.

    include_in_schema=False keeps /docs showing one path per operation.
    deprecated=True never reaches the spec as a consequence — get_openapi
    skips hidden routes entirely — so it is a note for the next reader here,
    not a client-visible signal.

    A redirect was the alternative and was rejected. A 308 changes the status
    code that uptime monitors and the site's JS already assert on, and the two
    callers that matter most do not follow redirects reliably: Discord's OAuth
    code exchange and the payment provider's webhook sender.
    """
    for router, mount in _LEGACY_MOUNTS:
        app.include_router(
            router, prefix=mount.legacy, include_in_schema=False, deprecated=True
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    startup_start = time.perf_counter()
    settings = get_settings()
    configure_logging(settings.log_level)
    log.info("starting", extra={"extra": {"env": settings.environment}})

    if not settings.admin_auth_configured:
        log.warning(
            "admin dashboard auth is not configured: set ADMIN_PASSWORD_HASH "
            "(or ADMIN_PASSWORD for dev). All logins will be refused."
        )

    # Blank means "sign session cookies with a per-process random key", which is
    # merely inconvenient on one process and silently broken on more than one:
    # a login is only honoured by the instance that issued it, so the dashboard
    # 401s on a random subset of every request fan-out. Anything not labelled
    # dev may be running replicas, so refuse to start rather than serve that.
    if not settings.admin_session_secret:
        if settings.environment != "dev":
            raise RuntimeError(
                "ADMIN_SESSION_SECRET is not set. Every process would sign admin "
                "session cookies with its own random key, so a multi-instance "
                "deployment rejects logins at random. Set it and redeploy."
            )
        log.warning(
            "ADMIN_SESSION_SECRET is not set: admin sessions die on restart and "
            "will not verify across processes. Fine for local dev only."
        )

    # Every payment call is blocking (Supabase, Binance, KeyAuth, IMAP) and
    # reaches the loop through a thread. See app/core/concurrency.py for why
    # asyncio's default executor is too small for that.
    configure_executor()

    if settings.payments_active:
        problems = settings.payment_config_problems()
        for problem in problems:
            log.warning("payment config", extra={"extra": {"problem": problem}})
        # Fail fast only where a half-configured gateway would take real money
        # without being able to deliver. Elsewhere a warning keeps local and CI
        # runs working, which is what the old import-time raise prevented.
        if problems and settings.environment == "prod":
            raise RuntimeError(f"payment configuration incomplete: {problems}")
    else:
        log.info("payments inactive: payment endpoints will return 503")

    app.state.container = await build_container()
    log.info(
        "startup complete",
        extra={"extra": {"seconds": round(time.perf_counter() - startup_start, 2)}},
    )
    try:
        yield
    finally:
        log.info("shutting down")
        await shutdown_container(app.state.container)
        shutdown_executor()


def _configure_cors(app: FastAPI, settings: Settings) -> None:
    """Register CORS.

    The wildcard/credentials combination is invalid per the CORS spec — a
    browser refuses to send cookies to `Access-Control-Allow-Origin: *`. The
    previous config paired the two, which would have silently broken the
    dashboard's session cookie. So: wildcard means public API only (no
    credentials); an explicit origin list gets credentials enabled.
    """
    origins = list(settings.cors_origin_list)

    if "*" in origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        return

    # The Vite dev server needs to reach the API during `npm run dev`.
    if settings.dashboard_origin and settings.dashboard_origin not in origins:
        origins.append(settings.dashboard_origin)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description="Harvest Bot ",
        lifespan=lifespan,
    )

    # Registration order matters and is inverted from the gateway's original.
    # Starlette applies middleware in reverse registration order, so the LAST
    # registered is outermost. The gateway added CORS first and the limiter
    # second, which put the limiter outside CORS — every 429 then went back
    # without CORS headers, and a browser showed a generic CORS failure
    # instead of the 429 body the site's JS parses. Registering the limiter
    # first puts CORS outside it, and lets preflight skip the limiter.
    app.add_middleware(RateLimitMiddleware, settings=settings)
    _configure_cors(app, settings)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error", extra={"extra": {"path": request.url.path, "error": str(exc)}})
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    # This service is API-only: no static mounts, no server-rendered pages.
    app.include_router(system_router, prefix="/api")
    app.include_router(website_router, prefix=WEBSITE)
    # Cookie-authenticated login for the operator admin endpoints. It was also
    # aliased under /api/chatbot/admin while the support bot lived here; that
    # alias is gone with the bot, which now serves its own.
    app.include_router(admin_auth_router, prefix="/api/admin")
    _include_legacy_aliases(app)

    @app.get("/")
    async def root() -> dict:
        """The gateway's public root.

        Stays a 200 JSON body rather than redirecting anywhere: uptime monitors
        and the rate limiter's "root" bucket already target this path, and a
        307 would change its status code for them.
        """
        return {"message": "Harvest Bot - Binance Payment Gateway"}

    @app.get("/debug/binance", tags=["system"])
    async def debug_binance() -> dict:
        """Can this host reach Binance at all?

        Payment verification fails identically whether the credentials are
        wrong or the outbound request never arrives, and the second is the more
        common cause on a new host: Binance geo-blocks a number of regions and
        cloud ranges, answering 451 from the edge before the API is involved.
        /api/v3/time is the cheapest way to tell those apart — public,
        unsigned, and unaffected by whether BINANCE_API_KEY is set.

        Always a 200, including on failure. The app's catch-all handler turns
        any exception into `{"detail": "Internal server error"}`, which would
        hide the one detail this endpoint exists to report, so the error is the
        payload instead of the status.
        """
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0)
            ) as client:
                r = await client.get(f"{BINANCE_BASE}/api/v3/time")
            return {
                "reachable": True,
                "status": r.status_code,
                # A geo-block is an HTML error page from the edge, not a JSON
                # body, and logging or rendering all of it is noise.
                "text": r.text[:500],
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
            }
        except Exception as exc:  # noqa: BLE001
            # The class name is the diagnosis: ConnectTimeout means blocked or
            # firewalled, ConnectError means DNS or no route, ReadTimeout means
            # reachable but slow.
            #
            # httpx raises several of these with an empty message —
            # ConnectTimeout in particular — so fall back to repr rather than
            # reporting a blank detail on the failure that matters most.
            detail = str(exc) or repr(exc)
            return {
                "reachable": False,
                "error": type(exc).__name__,
                "detail": detail[:500],
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
            }

    return app


app = create_app()
