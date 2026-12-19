"""GET /api/admin/system/binance — the outbound-connectivity probe (admin only).

The endpoint exists to answer one question on a freshly deployed host: does a
request to Binance leave this machine and come back. It is only worth having if
it still answers when the answer is "no", which is the whole subject of these
tests.
"""

from __future__ import annotations

import httpx
import pytest


def test_a_failure_is_reported_in_the_body_not_as_a_status(admin_client):
    """The behaviour that makes the endpoint useful.

    conftest blocks real sockets, so this exercises exactly the production
    case the probe is for: the outbound request does not complete. The app's
    catch-all handler would turn that into `{"detail": "Internal server
    error"}` with a 500 — an operator would learn nothing, which is why the
    endpoint catches for itself.
    """
    r = admin_client.get("/api/admin/system/binance")

    assert r.status_code == 200
    body = r.json()
    assert body["reachable"] is False
    assert body["error"] == "RuntimeError"
    assert "network access attempted" in body["detail"]
    assert isinstance(body["elapsed_ms"], int)


def test_a_reachable_host_reports_the_response(admin_client, monkeypatch):
    async def fake_get(self, url, *args, **kwargs):
        assert url == "https://api.binance.com/api/v3/time"
        return httpx.Response(200, json={"serverTime": 1700000000000})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    body = admin_client.get("/api/admin/system/binance").json()

    assert body["reachable"] is True
    assert body["status"] == 200
    assert "serverTime" in body["text"]


def test_a_geo_block_is_visible_rather_than_swallowed(admin_client, monkeypatch):
    """451 is the response that actually shows up on a blocked cloud range.

    It is a *successful* HTTP exchange, so `reachable` is true and the status
    is what distinguishes it — an operator reading only `reachable` would
    conclude the host is fine.
    """

    async def fake_get(self, url, *args, **kwargs):
        return httpx.Response(451, text="<html>Restricted location</html>")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    body = admin_client.get("/api/admin/system/binance").json()

    assert body["reachable"] is True
    assert body["status"] == 451
    assert "Restricted location" in body["text"]


def test_a_large_error_page_is_truncated(admin_client, monkeypatch):
    """Edge blocks answer with a full HTML page; the probe must not echo it."""

    async def fake_get(self, url, *args, **kwargs):
        return httpx.Response(403, text="x" * 10_000)

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    assert len(admin_client.get("/api/admin/system/binance").json()["text"]) == 500


@pytest.mark.parametrize(
    "exc,name",
    [
        (httpx.ConnectTimeout("timed out"), "ConnectTimeout"),
        (httpx.ConnectError("no route"), "ConnectError"),
        (httpx.ReadTimeout("slow"), "ReadTimeout"),
    ],
)
def test_the_transport_failure_mode_is_named(admin_client, monkeypatch, exc, name):
    """The class name is the diagnosis, so it has to survive into the body."""

    async def fake_get(self, url, *args, **kwargs):
        raise exc

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    body = admin_client.get("/api/admin/system/binance").json()
    assert body["reachable"] is False
    assert body["error"] == name
    # httpx raises ConnectTimeout with an empty message, so a naive str(exc)
    # reports a blank detail on the most common real failure.
    assert body["detail"]


def test_the_probe_needs_no_credentials(admin_client, monkeypatch):
    """/api/v3/time is unsigned, which is why it can run on a broken host.

    conftest blanks BINANCE_API_KEY, so a probe that had drifted into using
    the signed client would fail here for the wrong reason and mislead exactly
    when it is being trusted.
    """

    async def fake_get(self, url, *args, **kwargs):
        assert "signature" not in str(url)
        assert "X-MBX-APIKEY" not in kwargs.get("headers", {}) or {}
        return httpx.Response(200, json={"serverTime": 1})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    assert admin_client.get("/api/admin/system/binance").json()["reachable"] is True


def test_the_probe_is_not_public(client):
    """It reveals egress details of the host, so it sits behind admin login."""
    assert client.get("/api/admin/system/binance").status_code == 401
    assert client.get("/debug/binance").status_code == 404
