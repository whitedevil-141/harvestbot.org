"""Shared fixtures.

The suite is offline by construction. `client` builds a real app via
create_app(), and Settings reads .env from the working directory -- which on a
developer machine may hold live Binance, KeyAuth and database credentials.
Nothing here may reach a real provider, so independent guards apply:
credentials are blanked, payments are switched off, and the real HTTP
transports are replaced with a tripwire. Any one is sufficient; all are present
because the cost of the suite charging a real payment provider is not worth a
single point of failure.

The database is a throwaway SQLite file per test, so tests exercise the real
SQL (unique constraints, transactions) rather than a hand-written fake.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path

import pytest

# Both the current names and the legacy aliases they replaced -- Settings
# accepts either, so blanking only one form would leave the other live.
_CREDENTIAL_VARS = (
    "DATABASE_URL",
    "BINANCE_API_KEY",
    "BINANCE_API_SECRET",
    "API_KEY",
    "API_SECRET",
    "KEYAUTH_API_URL",
    "KEYAUTH_SELLER_KEY",
    "API_URL",
    "SELLER_KEY",
    "CMC_API_KEY",
    "PAYMENT_APP_SECRET",
    "APP_SECRET",
    "DISCORD_WEBHOOK_URL",
    "DISCORD_BOT_TOKEN",
    "DISCORD_CLIENT_SECRET",
    "DISCORD_GUILD_ID",
    "DISCORD_INVITE_CHANNEL_ID",
)

# Deployment settings that change how cookies and clients behave. A developer's .env
# may carry production values (a cookie Domain of .harvestbot.org means the test
# client never sends the session back), so tests start from the blank defaults.
_DEPLOYMENT_VARS = ("SESSION_COOKIE_DOMAIN", "SESSION_COOKIE_SECURE", "FORWARDED_ALLOW_IPS")

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True, scope="session")
def _no_production_credentials() -> None:
    """Blank every real credential for the whole session.

    Autouse and session-scoped on purpose: opt-in protection is protection a
    future test forgets. An explicit empty string beats .env because environment
    variables outrank the dotenv file in pydantic-settings.
    """
    for var in _CREDENTIAL_VARS + _DEPLOYMENT_VARS:
        os.environ[var] = ""
    os.environ["PAYMENTS_ENABLED"] = "false"
    os.environ["PRICING_MODE"] = "promo"
    os.environ["ENVIRONMENT"] = "dev"


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly if anything attempts a real HTTP request.

    Patched at the transport layer, not on httpx.Client.send: TestClient is
    itself an httpx.Client, so patching send would break every test. Only the
    transports that open real sockets are replaced; ASGITransport is untouched.
    """

    def blocked(self, request, *args, **kwargs):
        raise RuntimeError(
            f"network access attempted in tests: {request.method} {request.url}. "
            "Use dependency_overrides to inject a fake instead."
        )

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", blocked)
    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", blocked)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture
def app_env(db_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Environment for a full-app TestClient, with caches cleared."""
    from app.core.config import get_settings

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")
    monkeypatch.setenv("PAYMENTS_ENABLED", "false")
    # The limiter wraps every request. Off here so a test that loops over an
    # endpoint fails on its assertion, not on a 429.
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def run_async(coro):
    return asyncio.run(coro)


def create_schema() -> None:
    from app.core.config import get_settings
    from app.db.base import Base
    from app.db.session import create_engine

    async def go():
        engine = create_engine(get_settings())
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    run_async(go())


def seed_admin(email: str = ADMIN_EMAIL, password: str = ADMIN_PASSWORD) -> None:
    """Create the schema and one admin directly, before the app boots."""
    from app.core.config import get_settings
    from app.db.session import create_engine, create_sessionmaker
    from app.modules.auth import service

    create_schema()

    async def go():
        engine = create_engine(get_settings())
        async with create_sessionmaker(engine)() as db:
            await service.create_admin(db, email, password)
        await engine.dispose()

    run_async(go())


def sql(db_path: Path, query: str, params: tuple = ()) -> list[tuple]:
    """Run raw SQL against the test database (read or write)."""
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        conn.commit()
    return rows


@pytest.fixture
def client(app_env):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture
def admin_client(app_env, db_path):
    """A client already signed in as the seeded admin, CSRF header attached."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    seed_admin()
    with TestClient(create_app()) as c:
        r = c.post("/api/admin/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        yield c


@pytest.fixture(autouse=True)
def _reset_pricing_mode():
    """The dashboard's pricing choice is process-wide state; never let it leak."""
    from app.modules.payments import plans
    from app.modules.settings import service

    plans.set_runtime_mode(None)
    service._last_sync = 0.0
    yield
    plans.set_runtime_mode(None)
    service._last_sync = 0.0
