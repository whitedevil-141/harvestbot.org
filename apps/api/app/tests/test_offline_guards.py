"""The suite's safety net, asserted rather than assumed.

conftest blanks production credentials and blocks real HTTP. Both are silent
when they work, so a regression in either would go unnoticed until the day the
suite charged a real payment provider. These tests fail loudly instead.
"""
from __future__ import annotations

import os

import httpx
import pytest

from app.core.config import Settings
from app.tests.conftest import _CREDENTIAL_VARS


def test_production_credentials_are_blank():
    """No real credential may survive into the test process."""
    populated = [v for v in _CREDENTIAL_VARS if os.environ.get(v)]
    assert not populated, f"live credentials leaked into tests: {populated}"


def test_settings_reads_blank_credentials_even_though_dotenv_has_real_ones():
    """Environment variables must outrank .env.

    This is the assumption the whole guard rests on: the repo's .env holds
    live secrets, and blanking is only protective if it takes precedence.
    """
    settings = Settings()
    assert settings.binance_api_key == ""
    assert settings.supabase_key == ""
    assert settings.payments_active is False


def test_sync_network_is_blocked():
    with pytest.raises(RuntimeError, match="network access attempted"):
        httpx.Client().get("https://api.binance.com/api/v3/time")


async def test_async_network_is_blocked():
    with pytest.raises(RuntimeError, match="network access attempted"):
        async with httpx.AsyncClient() as client:
            await client.get("https://api.binance.com/api/v3/time")


def test_supabase_client_construction_is_blocked():
    import supabase

    with pytest.raises(RuntimeError, match="supabase.create_client"):
        supabase.create_client("https://example.supabase.co", "key")


def test_testclient_still_works(client):
    """The tripwire must not block the ASGI transport TestClient rides on."""
    assert client.get("/api/health").status_code == 200
