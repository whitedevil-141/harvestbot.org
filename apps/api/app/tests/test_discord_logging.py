"""What the operator sees in Discord: delivery, admin activity and security events."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.integrations.notifications import DiscordNotifier
from app.main import create_app
from app.tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, seed_admin

URL = "https://discord.test/api/webhooks/123/secret-token"


def notifier_with(handler) -> tuple[DiscordNotifier, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request, len(seen))

    http = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return DiscordNotifier(Settings(_env_file=None, discord_webhook_url=URL), http), seen


def body(request: httpx.Request) -> dict:
    return json.loads(request.content)


async def test_the_embed_never_pings_anyone():
    """Notes, usernames and redeem codes are free text; "@everyone" in one must not ping."""
    notifier, seen = notifier_with(lambda r, n: httpx.Response(204))
    await notifier.send_embed("t", "hello @everyone", [{"name": "Note", "value": "<@&123> @here", "inline": False}])
    assert body(seen[0])["allowed_mentions"] == {"parse": []}


async def test_oversized_content_is_clipped_not_rejected():
    notifier, seen = notifier_with(lambda r, n: httpx.Response(204))
    ok = await notifier.send_embed(
        "T" * 500,
        "D" * 9000,
        [{"name": f"n{i}", "value": "V" * 3000, "inline": True} for i in range(40)],
    )
    embed = body(seen[0])["embeds"][0]
    assert ok is True
    assert len(embed["title"]) <= 256 and len(embed["description"]) <= 4096
    assert len(embed["fields"]) == 25
    assert all(len(f["value"]) <= 1024 for f in embed["fields"])


async def test_a_rate_limited_post_is_retried_once():
    def handler(request, n):
        if n == 1:
            return httpx.Response(429, json={"retry_after": 0.1})
        return httpx.Response(204)

    notifier, seen = notifier_with(handler)
    assert await notifier.send_embed("t", "d", []) is True
    assert len(seen) == 2


async def test_a_rejected_post_is_reported_not_silent(caplog):
    notifier, seen = notifier_with(lambda r, n: httpx.Response(404, json={"message": "Unknown Webhook"}))
    with caplog.at_level("ERROR"):
        assert await notifier.send_embed("t", "d", []) is False
    assert len(seen) == 1
    log_text = " ".join(r.getMessage() + json.dumps(getattr(r, "extra", {})) for r in caplog.records)
    assert "rejected" in log_text and "Unknown Webhook" in log_text
    assert "secret-token" not in log_text  # the URL is a credential


async def test_a_network_failure_does_not_raise():
    def boom(request, n):
        raise httpx.ConnectError("down")

    notifier, _ = notifier_with(boom)
    assert await notifier.send_embed("t", "d", []) is False


async def test_an_unconfigured_notifier_is_a_noop():
    notifier = DiscordNotifier(Settings(_env_file=None), httpx.AsyncClient())
    assert notifier.configured is False
    assert await notifier.send_embed("t", "d", []) is False


async def test_admin_events_describe_the_change_and_carry_no_license_key():
    notifier, seen = notifier_with(lambda r, n: httpx.Response(204))
    await notifier.transaction_event(
        "removed",
        reference="tx-abc",
        amount=6.0,
        coin="USDT",
        network="TRX",
        plan="Monthly",
        actor="admin@example.com",
        reason="duplicate of #12",
    )
    embed = body(seen[0])["embeds"][0]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert embed["title"] == "Transaction Removed"
    assert fields["Amount"] == "$6 USDT" and fields["By"] == "admin@example.com"
    assert fields["Reason"] == "duplicate of #12" and fields["Reference"] == "`tx-abc`"
    assert "License Key" not in fields


# --- the routes actually announce ------------------------------------------


def settle(rec, count, timeout=2.0):
    """Notifications are fire-and-forget on the app's loop; wait for them to land."""
    import time

    deadline = time.monotonic() + timeout
    while len(rec.events) < count and time.monotonic() < deadline:
        time.sleep(0.01)


class Recorder:
    configured = True

    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    async def transaction_event(self, kind, **kw):
        self.events.append((kind, kw))

    async def security_event(self, title, description, fields, *, alert=False):
        self.events.append(("security:" + title, {"alert": alert, "fields": fields}))


@pytest.fixture
def recorded(admin_client):
    rec = Recorder()
    admin_client.app.state.notifier = rec
    return admin_client, rec


def test_adding_removing_and_restoring_are_each_announced(recorded):
    c, rec = recorded
    tid = c.post(
        "/api/admin/transactions",
        json={"reference_id": "d-1", "amount": "6", "network": "TRX", "note": "paid by hand", "key": "SECRET-KEY"},
    ).json()["id"]
    c.post(f"/api/admin/transactions/{tid}/void", json={"reason": "entered twice"})
    c.post(f"/api/admin/transactions/{tid}/restore", json={"reason": "was valid after all"})
    settle(rec, 3)

    assert [kind for kind, _ in rec.events] == ["added", "removed", "restored"]
    added, removed, restored = (kw for _, kw in rec.events)
    assert added["actor"] == ADMIN_EMAIL and added["note"] == "paid by hand" and added["plan"] == "Monthly"
    assert removed["reason"] == "entered twice" and restored["reason"] == "was valid after all"
    assert "SECRET-KEY" not in json.dumps(rec.events)


def test_a_failed_action_is_not_announced(recorded):
    c, rec = recorded
    c.post("/api/admin/transactions", json={"reference_id": "d-2", "amount": "6", "network": "TRX"})
    settle(rec, 1)
    rec.events.clear()
    dup = c.post("/api/admin/transactions", json={"reference_id": "d-2", "amount": "6", "network": "TRX"})
    missing = c.post("/api/admin/transactions/9999/void", json={"reason": "no such row"})
    assert (dup.status_code, missing.status_code) == (409, 404)
    time.sleep(0.1)
    assert rec.events == []


def test_a_notifier_that_errors_cannot_break_the_admin_action(admin_client):
    class Exploding(Recorder):
        async def transaction_event(self, kind, **kw):
            raise RuntimeError("discord is down")

    admin_client.app.state.notifier = Exploding()
    r = admin_client.post("/api/admin/transactions", json={"reference_id": "d-3", "amount": "6", "network": "TRX"})
    assert r.status_code == 201
    time.sleep(0.1)  # the failing task has run; it must not have surfaced anywhere
    assert admin_client.get("/api/admin/transactions").json()["total"] == 1


def test_sign_in_and_lockout_are_announced_once(app_env, db_path):
    seed_admin()
    with TestClient(create_app()) as c:
        rec = Recorder()
        c.app.state.notifier = rec

        assert (
            c.post("/api/admin/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).status_code == 200
        )
        settle(rec, 1)
        titles = [k for k, _ in rec.events]
        assert titles == ["security:Admin Signed In"]
        assert rec.events[0][1]["alert"] is False

        c.post("/api/admin/auth/logout", headers={"X-CSRF-Token": "x"})
        rec.events.clear()
        for _ in range(5):
            c.post("/api/admin/auth/login", json={"email": ADMIN_EMAIL, "password": "wrong-wrong-wrong"})
        for _ in range(4):  # hammering a locked account must not flood the channel
            assert c.post("/api/admin/auth/login", json={"email": ADMIN_EMAIL, "password": "x" * 12}).status_code == 429
        settle(rec, 1)
        time.sleep(0.1)
        locks = [(k, v) for k, v in rec.events if k == "security:Admin Sign-in Locked"]
        assert len(locks) == 1 and locks[0][1]["alert"] is True
