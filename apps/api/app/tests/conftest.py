"""Shared fixtures.

The suite is offline by construction. `client` builds a real app via
create_app(), and Settings reads .env from the working directory — which now
holds live Binance, KeyAuth, Supabase and Discord credentials. Nothing here
may be allowed to reach a real provider, so three independent guards apply:
credentials are blanked, payments are switched off, and the real HTTP
transports are replaced with a tripwire. Any one of them is sufficient; all
three are present because the cost of the suite charging a real payment
provider is not worth a single point of failure.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

# Both the current names and the legacy aliases they replaced — Settings
# accepts either, so blanking only one form would leave the other live.
_CREDENTIAL_VARS = (
    "SUPABASE_URL", "SUPABASE_KEY",
    "BINANCE_API_KEY", "BINANCE_API_SECRET", "API_KEY", "API_SECRET",
    "KEYAUTH_API_URL", "KEYAUTH_SELLER_KEY", "API_URL", "SELLER_KEY",
    "CMC_API_KEY",
    "PAYMENT_APP_SECRET", "APP_SECRET",
    "DISCORD_WEBHOOK_URL", "DISCORD_BOT_TOKEN", "DISCORD_CLIENT_SECRET",
    "EMAIL_USER", "EMAIL_PASS", "IMAP_SERVER",
)


@pytest.fixture(autouse=True, scope="session")
def _no_production_credentials() -> None:
    """Blank every real credential for the whole session.

    Autouse and session-scoped on purpose: opt-in protection is protection
    that a future test forgets. An explicit empty string beats .env because
    environment variables outrank the dotenv file in pydantic-settings —
    leaving the var unset would let the real value through.
    """
    for var in _CREDENTIAL_VARS:
        os.environ[var] = ""
    # Payments off by default; individual tests re-enable with fakes.
    os.environ["PAYMENTS_ENABLED"] = "false"
    # Pin the price list so a local .env cannot change what the suite accepts.
    os.environ["PRICING_MODE"] = "promo"


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly if anything attempts a real HTTP request.

    Patched at the transport layer, not on httpx.Client.send: TestClient is
    itself an httpx.Client, so patching send would break every test in the
    suite. Only the transports that open real sockets are replaced —
    ASGITransport, which TestClient uses, is untouched.
    """
    def blocked(self, request, *args, **kwargs):
        raise RuntimeError(
            f"network access attempted in tests: {request.method} {request.url}. "
            "Use dependency_overrides to inject a fake instead."
        )

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", blocked)
    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", blocked)

    def no_supabase(*args, **kwargs):
        raise RuntimeError("supabase.create_client called in tests")

    monkeypatch.setattr("supabase.create_client", no_supabase)


@pytest.fixture
def app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Environment for a full-app TestClient, with caches cleared."""
    from app.core.config import get_settings

    monkeypatch.setenv("ADMIN_PASSWORD", "test-password")
    monkeypatch.setenv("ADMIN_SESSION_SECRET", "test-secret")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173")
    # No payment clients are built, so the lifespan constructs no Supabase
    # client, no HTTP pools and no KeyAuth warm-up task.
    monkeypatch.setenv("PAYMENTS_ENABLED", "false")
    # The limiter wraps every request once it exists. Off here so a test that
    # loops over an endpoint fails on its assertion, not on a 429.
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    # Settings is lru_cached; without this the first test's paths leak into all
    # the others.
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client(app_env):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as test_client:
        yield test_client
