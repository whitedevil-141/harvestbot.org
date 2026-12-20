"""The pricing mode an admin sets from the dashboard.

It must change what checkout accepts (not just what a page shows), survive a
restart, be audited and announced, and never be settable by anyone signed out.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.container import get_payments
from app.main import create_app
from app.modules.settings import service as settings_service
from app.tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, seed_admin, sql
from app.tests.test_discord_logging import Recorder, settle
from app.tests.test_payments_api import FakeBinance, FakePayments

ADMIN = "/api/admin/settings/pricing"
PUBLIC = "/api/website/pricing"


def prices(body) -> list[int]:
    return [p["price"] for p in body["plans"]]


def set_mode(c, mode, **extra):
    return c.put(ADMIN, json={"mode": mode, **extra})


class TestAdminEndpoint:
    def test_defaults_to_the_environment_value(self, admin_client):
        body = admin_client.get(ADMIN).json()
        assert (body["mode"], body["source"], body["env_default"]) == ("promo", "environment", "promo")
        assert body["updated_by"] is None and prices(body) == [1, 3, 6, 25]
        assert [o["mode"] for o in body["options"]] == ["promo", "regular", "both"]

    def test_changing_it_takes_effect_and_is_attributed(self, admin_client):
        r = set_mode(admin_client, "regular")
        assert r.status_code == 200
        body = r.json()
        assert (body["mode"], body["source"], body["updated_by"]) == ("regular", "dashboard", ADMIN_EMAIL)
        assert prices(body) == [2, 5, 8, 35] and all(not p["on_sale"] for p in body["plans"])
        assert admin_client.get(ADMIN).json()["mode"] == "regular"

    def test_an_unknown_mode_is_rejected(self, admin_client):
        assert set_mode(admin_client, "half-price").status_code == 422
        assert admin_client.get(ADMIN).json()["source"] == "environment"

    def test_signed_out_callers_get_nothing(self, client):
        assert client.get(ADMIN).status_code == 401
        assert set_mode(client, "regular").status_code == 401

    def test_a_change_without_the_csrf_token_is_refused(self, admin_client):
        del admin_client.headers["X-CSRF-Token"]
        assert set_mode(admin_client, "regular").status_code == 403
        assert admin_client.get(ADMIN).json()["source"] == "environment"

    def test_it_is_audited_once_per_real_change(self, admin_client, db_path):
        set_mode(admin_client, "regular", reason="sale over")
        set_mode(admin_client, "regular")  # no-op: same value
        set_mode(admin_client, "both")
        rows = sql(
            db_path,
            "SELECT action, entity_id, reason, before, after FROM audit_log WHERE action LIKE 'settings.%' ORDER BY id",
        )
        assert len(rows) == 2
        assert rows[0][:3] == ("settings.pricing_mode.update", "pricing_mode", "sale over")
        assert '"promo"' in rows[0][3] and '"regular"' in rows[0][4]
        assert '"regular"' in rows[1][3] and '"both"' in rows[1][4]

    def test_a_change_is_announced_in_discord_but_a_noop_is_not(self, admin_client):
        rec = Recorder()
        admin_client.app.state.notifier = rec
        set_mode(admin_client, "regular", reason="sale over")
        settle(rec, 1)
        title, payload = rec.events[0]
        assert title == "security:Pricing Mode Changed"
        names = {f["name"]: f["value"] for f in payload["fields"]}
        assert (names["From"], names["To"], names["Changed By"]) == ("promo", "regular", ADMIN_EMAIL)
        assert names["Accepted Prices (USDT)"] == "2, 5, 8, 35" and names["Reason"] == "sale over"
        rec.events.clear()
        set_mode(admin_client, "regular")
        import time

        time.sleep(0.1)
        assert rec.events == []


class TestPublicEndpoint:
    def test_needs_no_sign_in_and_follows_the_mode(self, admin_client):
        anonymous = TestClient(admin_client.app)  # no cookie, no CSRF header
        body = anonymous.get(PUBLIC).json()
        assert body["mode"] == "promo" and prices(body) == [1, 3, 6, 25]
        assert body["plans"][0] == {
            "id": "7d",
            "label": "Weekly",
            "days": 7,
            "price": 1,
            "original_price": 2,
            "on_sale": True,
        }
        set_mode(admin_client, "regular")
        regular = anonymous.get(PUBLIC)
        assert regular.json()["mode"] == "regular" and prices(regular.json()) == [2, 5, 8, 35]
        assert "max-age" in regular.headers["cache-control"]

    def test_both_shows_the_sale_prices(self, admin_client):
        set_mode(admin_client, "both")
        assert prices(admin_client.get(PUBLIC).json()) == [1, 3, 6, 25]

    def test_it_is_not_aliased_at_the_legacy_prefix(self, client):
        assert client.get("/api/v1/pricing").status_code == 404


class TestPersistence:
    def test_the_choice_survives_a_restart(self, app_env, db_path):
        seed_admin()
        with TestClient(create_app()) as first:
            r = first.post("/api/admin/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
            first.headers["X-CSRF-Token"] = r.json()["csrf_token"]
            assert set_mode(first, "regular").status_code == 200
        from app.modules.payments import plans

        plans.set_runtime_mode(None)  # a fresh process starts with no memory of it
        with TestClient(create_app()) as second:
            assert second.get(PUBLIC).json()["mode"] == "regular"

    def test_another_instance_changing_it_is_picked_up(self, client, monkeypatch):
        monkeypatch.setattr(settings_service, "SYNC_TTL_SECONDS", 0.0)
        assert client.get(PUBLIC).json()["mode"] == "promo"
        sql(
            client.app.state.engine.url.database,
            "INSERT INTO app_settings (key, value, updated_at) VALUES ('pricing_mode', 'regular', CURRENT_TIMESTAMP)",
        )
        assert client.get(PUBLIC).json()["mode"] == "regular"

    def test_a_corrupt_stored_value_cannot_take_checkout_down(self, client, monkeypatch):
        monkeypatch.setattr(settings_service, "SYNC_TTL_SECONDS", 0.0)
        sql(
            client.app.state.engine.url.database,
            "INSERT INTO app_settings (key, value, updated_at) VALUES ('pricing_mode', 'garbage', CURRENT_TIMESTAMP)",
        )
        assert client.get(PUBLIC).json()["mode"] == "promo"


@pytest.fixture
def checkout(app_env, db_path, monkeypatch):
    """An admin session and the real verify endpoint on one app, providers faked."""
    monkeypatch.setenv("PAYMENT_APP_SECRET", "test-app-secret")
    seed_admin()
    app = create_app()
    payments = FakePayments(binance=FakeBinance(amount=Decimal("8")))
    payments._app = app
    app.dependency_overrides[get_payments] = lambda: payments
    with TestClient(app) as c:
        r = c.post("/api/admin/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        yield c


def verify(c, tx):
    return c.post("/api/website/payments/verify", json={"tx_id": tx, "coin": "USDT"})


class TestCheckoutFollowsTheDashboard:
    """The point of the feature: a regular-price payment is refused in promo mode
    and accepted the moment an admin switches to regular."""

    def test_switching_the_mode_changes_what_verify_accepts(self, checkout):
        assert verify(checkout, "tx-promo-1").status_code == 400  # 8 is a regular price

        set_mode(checkout, "regular")
        accepted = verify(checkout, "tx-regular-1")
        assert accepted.status_code == 200 and accepted.json()["plan_days"] == 30

        set_mode(checkout, "promo")
        assert verify(checkout, "tx-promo-2").status_code == 400

    def test_both_accepts_either_list(self, checkout):
        set_mode(checkout, "both")
        assert verify(checkout, "tx-both-1").status_code == 200


def test_the_price_helpers_honour_the_dashboard_choice():
    """Binance matching calls these with no mode argument, from worker threads."""
    from app.modules.payments import plans

    assert plans.adjust_amount(Decimal("8")) == Decimal("6")  # promo: snaps down
    plans.set_runtime_mode("regular")
    assert plans.adjust_amount(Decimal("8")) == Decimal("8") and plans.plan_days(8) == 30
    plans.set_runtime_mode(None)
    assert plans.current_mode() == "promo"
    with pytest.raises(ValueError):
        plans.set_runtime_mode("nonsense")


class TestAGiftCardPaidAtTheOldPrice:
    """Gift cards are redeemed at Binance before the amount is checked, so a card
    bought for the previous price list is already spent when it is refused. It
    must be recorded and alerted, never silently lost."""

    def test_it_is_recorded_and_the_operator_is_alerted(self, app_env, db_path, monkeypatch):
        monkeypatch.setenv("PAYMENT_APP_SECRET", "test-app-secret")
        seed_admin()
        app = create_app()
        payments = FakePayments(binance=FakeBinance(amounts={"GIFT-1": Decimal("1")}))
        payments._app = app
        app.dependency_overrides[get_payments] = lambda: payments
        with TestClient(app) as c:
            r = c.post("/api/admin/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
            c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
            set_mode(c, "regular")  # a $1 card is a promo price

            resp = c.post("/api/website/payments/verify", json={"redeem_code": "GIFT-1"})
            assert resp.status_code != 200 and "key" not in resp.json()

            rows = sql(db_path, "SELECT reference_id, amount FROM verified_payments")
            assert ("GIFT-1", 1) in [(ref, int(amt)) for ref, amt in rows]  # recorded: a replay now 409s
            alerts = [e for e in payments.notifier.sent if e.get("title") == "Gift Cards Redeemed - Not Fulfilled"]
            assert len(alerts) == 1
            replay = c.post("/api/website/payments/verify", json={"redeem_code": "GIFT-1"})
            assert replay.status_code == 409
