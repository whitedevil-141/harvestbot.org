"""Rate limiter behaviour.

The limiter is off for the rest of the suite, so it is exercised explicitly
here. The 429 body shape is load-bearing — the site's JS reads these keys —
and the exemptions are what keep an operator from locking themselves out of
the admin API.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.rate_limit import (
    EXEMPT_PREFIXES,
    SlidingWindowLimiter,
    build_route_limits,
    client_identity,
)
from app.main import create_app


class FakeRequest:
    def __init__(self, headers=None, host="1.2.3.4"):
        self.headers = headers or {}
        self.client = type("C", (), {"host": host})()


class TestLimiter:
    def test_allows_up_to_the_limit_then_blocks(self):
        limiter = SlidingWindowLimiter()
        assert all(limiter.check("ip:a", "b", 3, 60) is None for _ in range(3))
        retry = limiter.check("ip:a", "b", 3, 60)
        assert retry is not None and retry >= 1

    def test_identities_are_independent(self):
        limiter = SlidingWindowLimiter()
        for _ in range(3):
            limiter.check("ip:a", "b", 3, 60)
        assert limiter.check("ip:other", "b", 3, 60) is None

    def test_buckets_are_independent(self):
        limiter = SlidingWindowLimiter()
        for _ in range(3):
            limiter.check("ip:a", "bucket1", 3, 60)
        assert limiter.check("ip:a", "bucket2", 3, 60) is None

    def test_window_expiry_releases_the_bucket(self):
        limiter = SlidingWindowLimiter()
        # A zero-length window means every prior hit is already outside it.
        for _ in range(5):
            assert limiter.check("ip:a", "b", 1, 0) is None


class TestIdentity:
    def test_api_key_beats_ip(self):
        """Channel adapters share a source IP; keying on it would let one
        adapter exhaust the bucket for every user behind it."""
        a = client_identity(FakeRequest({"x-api-key": "key-1"}))
        b = client_identity(FakeRequest({"x-api-key": "key-2"}))
        assert a != b
        assert a.startswith("k:")
        # The raw key must not appear in the bucket key.
        assert "key-1" not in a

    def test_falls_back_to_forwarded_for_then_peer(self):
        assert client_identity(FakeRequest({"x-forwarded-for": "9.9.9.9, 10.0.0.1"})) == "ip:9.9.9.9"
        assert client_identity(FakeRequest()) == "ip:1.2.3.4"


class TestRouteLimits:
    def test_gateway_limits_match_configuration(self):
        limits = build_route_limits(Settings(_env_file=None))
        assert limits[("POST", "/api/website/payments/verify")] == ("verify_payment", 5, 60)
        assert limits[("GET", "/api/website/stats")] == ("stats", 60, 60)

    @pytest.mark.parametrize(
        "method,new,legacy",
        [
            ("POST", "/api/website/payments/verify", "/api/v1/payments/verify"),
            ("GET", "/api/website/stats", "/api/v1/stats"),
            ("GET", "/api/website/auth/discord/login", "/api/auth/discord/login"),
            ("POST", "/api/website/payment/webhook", "/api/payment/webhook"),
            ("GET", "/api/health", "/api/v1/health"),
        ],
    )
    def test_alias_and_canonical_share_one_spec(self, method, new, legacy):
        """The invariant the derivation in build_route_limits exists for.

        Both paths reach the same handler, so they must resolve to the same
        bucket name as well as the same numbers — sharing the name is what
        stops a client doubling its allowance by alternating between them.
        """
        limits = build_route_limits(Settings(_env_file=None))
        assert limits[(method, new)] == limits[(method, legacy)]

    def test_admin_surfaces_are_exempt_under_every_prefix(self):
        """The operator surface must not be throttled: an admin polling verified
        payments would otherwise lock themselves out of the shared bucket. Every
        path it answers on — canonical, legacy alias, and the login endpoint — is
        exempt."""
        for prefix in (
            "/api/admin/auth/check",
            "/api/website/admin/verified_payments",
            "/api/v1/admin/verified_payments",
        ):
            assert prefix.startswith(EXEMPT_PREFIXES), prefix


@pytest.fixture
def limited_client(app_env, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("HEALTH_RL_MAX_REQUESTS", "3")
    with TestClient(create_app()) as client:
        yield client


class TestMiddleware:
    def test_429_body_shape_is_preserved(self, limited_client):
        for _ in range(3):
            assert limited_client.get("/api/v1/health").status_code == 200

        r = limited_client.get("/api/v1/health")
        assert r.status_code == 429
        body = r.json()
        # These exact keys are parsed by the site's frontend.
        assert body["error"] == "rate_limit_exceeded"
        assert "message" in body
        assert isinstance(body["retry_after"], int)
        assert r.headers["Retry-After"]

    def test_429_carries_cors_headers(self, limited_client):
        """CORS must wrap the limiter, or the browser reports a CORS failure
        instead of surfacing the 429."""
        for _ in range(4):
            r = limited_client.get(
                "/api/v1/health", headers={"Origin": "http://localhost:5173"}
            )
        assert r.status_code == 429
        assert "access-control-allow-origin" in {k.lower() for k in r.headers}

    def test_admin_api_is_exempt(self, limited_client):
        """An admin poll must not consume an operator's allowance."""
        for _ in range(10):
            r = limited_client.get("/api/admin/auth/check")
        assert r.status_code != 429

    def test_docs_are_exempt(self, limited_client):
        for _ in range(10):
            r = limited_client.get("/openapi.json")
        assert r.status_code == 200
