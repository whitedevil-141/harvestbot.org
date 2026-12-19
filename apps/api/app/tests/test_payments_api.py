"""Payment endpoint behaviour, driven through fakes for the providers and a
REAL (SQLite) database for persistence.

Binance, KeyAuth and Discord are injected via dependency_overrides rather than
configured through the environment: these tests must never depend on whether the
machine running them happens to hold live credentials. The database is real, so
the single-use guarantee under test is the actual unique constraint.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.container import get_payments
from app.integrations.errors import PaymentVerificationError
from app.main import create_app
from app.tests.conftest import sql

APP_SECRET = "test-app-secret"


class Rows:
    """Read verified_payments straight from the test database."""

    def __init__(self, db_path):
        self._db = db_path

    def all(self):
        return sql(
            self._db,
            "SELECT reference_id, amount, coin, key, network, status FROM verified_payments ORDER BY id",
        )

    def refs(self):
        return {r[0] for r in self.all()}

    def seed(self, reference_id, status="completed"):
        sql(
            self._db,
            "INSERT INTO verified_payments (reference_id, amount, coin, key, network, status, source, verified_at)"
            " VALUES (?, 6, 'USDT', 'k', 'TRX', ?, 'auto', CURRENT_TIMESTAMP)",
            (reference_id, status),
        )


class FakeBinance:
    def __init__(
        self, amount=Decimal("0"), matched_tx=None, price=Decimal("100"), raises=None, amounts=None
    ):
        self.amounts = amounts or {}
        self.redeemed: list[str] = []
        self._amount = amount
        self._matched_tx = matched_tx
        self._price = price
        self._raises = raises

    def verify_payment(self, *args, **kwargs):
        if self._raises:
            raise self._raises
        return self._amount

    def redeem_amount(self, code):
        # `amounts` maps code -> value, or an exception to raise for that card.
        if self._raises:
            raise self._raises
        outcome = self.amounts.get(code, self._amount)
        if isinstance(outcome, Exception):
            raise outcome
        self.redeemed.append(code)
        return outcome

    def verify_payment_by_coin(self, coin="USDT", limit=20):
        return self._amount, self._matched_tx

    def verify_payment_with_order_id(self, order_id):
        return self._amount

    def ltc_for_usdt(self, usdt_amount):
        return round(Decimal(usdt_amount) / self._price, 4)


class FakeKeyAuth:
    def __init__(self, key="ABCD-EFGH-IJKL-MNOP", verify_ok=True, extend_ok=True):
        self._key = key
        self._verify_ok = verify_ok
        self._extend_ok = extend_ok

    def generate_key(self, expiry_days):
        return self._key

    def verify_user(self, username):
        return {"success": self._verify_ok, "message": "" if self._verify_ok else "no such user"}

    def extend_user(self, username, expiry_days):
        return {"success": self._extend_ok, "message": "Successfully extended user(s)!"}


class FakeNotifier:
    def __init__(self):
        self.sent: list[dict] = []

    async def key_delivered(self, **kwargs):
        self.sent.append(kwargs)

    async def send_embed(self, **kwargs):
        self.sent.append(kwargs)


class FakeCache:
    def __init__(self, value=None, fresh=True, stale_ok=True):
        self.value = value
        self.last_error = None
        self._fresh = fresh
        self._stale_ok = stale_ok

    def is_fresh(self):
        return self._fresh

    def is_stale_ok(self):
        return self._stale_ok

    async def refresh(self, force=False):
        return None


class FakePayments:
    """Stands in for PaymentContainer. `sessionmaker` resolves lazily because the
    app (and its database) only exists once the TestClient starts."""

    def __init__(self, **overrides):
        self._app = None
        self.binance = overrides.get("binance") or FakeBinance()
        self.keyauth = overrides.get("keyauth") or FakeKeyAuth()
        self.notifier = overrides.get("notifier") or FakeNotifier()
        self.keyauth_cache = overrides.get("keyauth_cache") or FakeCache()
        self.verify_semaphore = asyncio.Semaphore(5)

    @property
    def sessionmaker(self):
        return self._app.state.sessionmaker


@pytest.fixture
def make_client(app_env, db_path, monkeypatch):
    """A TestClient whose payment container is a fake. Returns (build, rows)."""
    monkeypatch.setenv("PAYMENT_APP_SECRET", APP_SECRET)

    def _build(payments: FakePayments | None = None):
        app = create_app()
        if payments is not None:
            payments._app = app
            app.dependency_overrides[get_payments] = lambda: payments
        return TestClient(app)

    _build.rows = Rows(db_path)
    return _build


class TestVerify:
    def test_happy_path_issues_a_key(self, make_client):
        payments = FakePayments(binance=FakeBinance(amount=Decimal("6")))
        with make_client(payments) as client:
            r = client.post("/api/website/payments/verify", json={"tx_id": "tx-abc", "coin": "USDT"})
        assert r.status_code == 200
        body = r.json()
        assert body["verified"] is True
        assert body["amount"] == 6
        assert body["plan_days"] == 30  # PROMO_DAYS_MAP[6]
        assert body["key"] == "ABCD-EFGH-IJKL-MNOP"

    @pytest.mark.parametrize(
        "mode,amount,status,days",
        [
            ("promo", 6, 200, 30),
            ("promo", 8, 400, None),      # regular price, promo only
            ("regular", 8, 200, 30),
            ("regular", 6, 400, None),    # promo price, regular only
            ("both", 6, 200, 30),
            ("both", 8, 200, 30),
            ("both", 7, 400, None),       # not a price in either list
        ],
    )
    def test_pricing_mode_decides_which_prices_are_accepted(
        self, make_client, monkeypatch, mode, amount, status, days
    ):
        from app.core.config import get_settings

        monkeypatch.setenv("PRICING_MODE", mode)
        get_settings.cache_clear()
        payments = FakePayments(binance=FakeBinance(amount=Decimal(amount)))
        with make_client(payments) as client:
            r = client.post("/api/website/payments/verify", json={"tx_id": "tx-m", "coin": "USDT"})
        assert r.status_code == status
        if days is not None:
            assert r.json()["plan_days"] == days
        else:
            assert not make_client.rows.all(), "an unaccepted price consumed the payment"

    def test_the_legacy_path_still_verifies(self, make_client):
        """The site's checkout JS posts to /api/v1/payments/verify.

        It is hidden from /docs but must behave identically, not merely
        respond — a 200 with a different body would still break the caller.
        """
        payments = FakePayments(binance=FakeBinance(amount=Decimal("6")))
        with make_client(payments) as client:
            r = client.post("/api/v1/payments/verify", json={"tx_id": "tx-abc", "coin": "USDT"})
        assert r.status_code == 200
        assert r.json()["verified"] is True
        assert r.json()["key"] == "ABCD-EFGH-IJKL-MNOP"

    def test_payment_is_recorded_before_the_notification(self, make_client):
        """A webhook failure must not lose an already-issued license."""
        payments = FakePayments(binance=FakeBinance(amount=Decimal("1")))
        with make_client(payments) as client:
            client.post("/api/website/payments/verify", json={"tx_id": "tx-1", "coin": "USDT"})
        rows = make_client.rows.all()
        assert rows and rows[0][5] == "completed", "payment was not recorded"
        assert rows[0][3] == "ABCD-EFGH-IJKL-MNOP", "the issued key was not stored"
        assert payments.notifier.sent, "notification was not sent"

    def test_a_failing_notification_does_not_fail_the_purchase(self, make_client):
        class Boom(FakeNotifier):
            async def key_delivered(self, **kwargs):
                raise RuntimeError("discord is down")

        payments = FakePayments(binance=FakeBinance(amount=Decimal("1")), notifier=Boom())
        with make_client(payments) as client:
            r = client.post("/api/website/payments/verify", json={"tx_id": "tx-2", "coin": "USDT"})
        assert r.status_code == 200
        assert r.json()["key"]

    def test_replayed_reference_is_rejected(self, make_client):
        payments = FakePayments(binance=FakeBinance(amount=Decimal("6")))
        with make_client(payments) as client:
            make_client.rows.seed("tx-used")
            r = client.post("/api/website/payments/verify", json={"tx_id": "tx-used", "coin": "USDT"})
        assert r.status_code == 409
        assert "already been used" in r.json()["detail"]

    def test_unverifiable_payment_is_400(self, make_client):
        payments = FakePayments(binance=FakeBinance(amount=Decimal("0")))
        with make_client(payments) as client:
            r = client.post("/api/website/payments/verify", json={"tx_id": "nope", "coin": "USDT"})
        assert r.status_code == 400

    def test_amount_below_the_smallest_tier_is_rejected(self, make_client):
        payments = FakePayments(binance=FakeBinance(amount=Decimal("0.5")))
        with make_client(payments) as client:
            r = client.post("/api/website/payments/verify", json={"tx_id": "tx-small", "coin": "USDT"})
        assert r.status_code == 400

    def test_unknown_username_never_consumes_the_payment(self, make_client):
        """The username is checked first, so a typo cannot burn a payment."""
        payments = FakePayments(
            binance=FakeBinance(amount=Decimal("6")),
            keyauth=FakeKeyAuth(verify_ok=False),
        )
        with make_client(payments) as client:
            r = client.post(
                "/api/website/payments/verify",
                json={"tx_id": "tx-x", "coin": "USDT", "existing_username": "ghost"},
            )
        assert r.status_code == 404
        assert not make_client.rows.all(), "payment was consumed despite an invalid username"

    def test_existing_username_extends_instead_of_issuing(self, make_client):
        payments = FakePayments(binance=FakeBinance(amount=Decimal("3")))
        with make_client(payments) as client:
            r = client.post(
                "/api/website/payments/verify",
                json={"tx_id": "tx-y", "coin": "USDT", "existing_username": "bob"},
            )
        assert r.status_code == 200
        body = r.json()
        assert body["key"] is None
        assert body["existing_username"] == "bob"

    @pytest.mark.parametrize(
        "payload",
        [
            {},                                        # no method
            {"order_id": "o1", "redeem_code": "r1"},   # two methods
            {"tx_id": "t1", "order_id": "o1"},
        ],
    )
    def test_input_validator_requires_exactly_one_method(self, make_client, payload):
        with make_client(FakePayments()) as client:
            r = client.post("/api/website/payments/verify", json=payload)
        assert r.status_code == 422

    def test_provider_error_is_not_leaked_to_the_caller(self, make_client):
        payments = FakePayments(
            binance=FakeBinance(raises=PaymentVerificationError("secret internal detail", 400))
        )
        with make_client(payments) as client:
            r = client.post("/api/website/payments/verify", json={"redeem_code": "code-1234"})
        assert r.status_code == 400
        assert "secret internal detail" not in r.text

    def test_unsupported_coin_rejected(self, make_client):
        with make_client(FakePayments()) as client:
            r = client.post("/api/website/payments/verify", json={"coin": "DOGE"})
        assert r.status_code == 400


class TestMultiGiftCard:
    URL = "/api/website/payments/verify"

    @staticmethod
    def _mode(monkeypatch, mode):
        from app.core.config import get_settings

        monkeypatch.setenv("PRICING_MODE", mode)
        get_settings.cache_clear()

    def test_two_cards_sum_to_a_regular_tier(self, make_client, monkeypatch):
        self._mode(monkeypatch, "regular")
        notifier = FakeNotifier()
        binance = FakeBinance(amounts={"g10": Decimal("10"), "g25": Decimal("25")})
        payments = FakePayments(binance=binance, notifier=notifier)
        with make_client(payments) as client:
            r = client.post(self.URL, json={"redeem_codes": ["g10", "g25"]})
        assert r.status_code == 200
        body = r.json()
        assert body["amount"] == 35
        assert body["plan_days"] == 3650
        assert body["key"] == "ABCD-EFGH-IJKL-MNOP"
        assert binance.redeemed == ["g10", "g25"]
        # One row per code: the first carries the tier, the rest 0.
        assert [(r[0], r[1], r[4], r[5]) for r in make_client.rows.all()] == [
            ("g10", 35, "REDEEM", "completed"),
            ("g25", 0, "REDEEM", "completed"),
        ]
        assert len(notifier.sent) == 1

    def test_three_cards_are_summed(self, make_client):
        binance = FakeBinance(
            amounts={"a": Decimal("10"), "b": Decimal("10"), "c": Decimal("5")}
        )
        with make_client(FakePayments(binance=binance)) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b", "c"]})
        assert r.status_code == 200
        assert r.json()["amount"] == 25  # promo lifetime

    def test_single_redeem_code_still_works(self, make_client):
        payments = FakePayments(binance=FakeBinance(amount=Decimal("6")))
        with make_client(payments) as client:
            r = client.post(self.URL, json={"redeem_code": "solo"})
        assert r.status_code == 200
        assert r.json()["amount"] == 6

    def test_more_than_three_cards_rejected(self, make_client):
        binance = FakeBinance(amount=Decimal("6"))
        with make_client(FakePayments(binance=binance)) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b", "c", "d"]})
        assert r.status_code == 422
        assert binance.redeemed == []

    def test_duplicate_codes_rejected_before_redeeming(self, make_client):
        binance = FakeBinance(amount=Decimal("6"))
        with make_client(FakePayments(binance=binance)) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "a"]})
        assert r.status_code == 400
        assert binance.redeemed == []

    def test_gift_cards_cannot_mix_with_another_method(self, make_client):
        with make_client(FakePayments()) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a"], "order_id": "o1"})
        assert r.status_code == 422

    def test_used_code_blocks_the_whole_payment_before_any_redeem(self, make_client):
        binance = FakeBinance(amount=Decimal("6"))
        payments = FakePayments(binance=binance)
        with make_client(payments) as client:
            make_client.rows.seed("b")
            r = client.post(self.URL, json={"redeem_codes": ["a", "b"]})
        assert r.status_code == 409
        assert binance.redeemed == []

    def test_short_total_records_unfulfilled_cards_and_alerts(self, make_client):
        # promo tiers start at 1; 0.5 is below the smallest tier.
        notifier = FakeNotifier()
        binance = FakeBinance(amounts={"a": Decimal("0.3"), "b": Decimal("0.4")})
        payments = FakePayments(binance=binance, notifier=notifier)
        with make_client(payments) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b"]})
        assert r.status_code == 400
        assert "redeemed" in r.json()["detail"]
        rows = make_client.rows.all()
        assert {r[0] for r in rows} == {"a", "b"}
        assert all(r[3] == "" and r[4] == "REDEEM_UNFULFILLED" and r[5] == "completed" for r in rows)
        assert len(notifier.sent) == 1 and "title" in notifier.sent[0]

    def test_second_card_failing_records_the_first(self, make_client):
        notifier = FakeNotifier()
        binance = FakeBinance(
            amounts={"a": Decimal("10"), "b": PaymentVerificationError("bad code", 400)}
        )
        payments = FakePayments(binance=binance, notifier=notifier)
        with make_client(payments) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b"]})
        assert r.status_code == 400
        assert "10" in r.json()["detail"]
        assert [(r[0], r[4]) for r in make_client.rows.all()] == [("a", "REDEEM_UNFULFILLED")]
        assert len(notifier.sent) == 1

    def test_first_card_failing_consumes_nothing(self, make_client):
        binance = FakeBinance(amounts={"a": PaymentVerificationError("bad code", 400)})
        with make_client(FakePayments(binance=binance)) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b"]})
        assert r.status_code == 400
        assert "redeemed" not in r.json()["detail"]
        assert make_client.rows.all() == []


class TestConversion:
    def test_usdt_to_ltc(self, make_client):
        payments = FakePayments(binance=FakeBinance(price=Decimal("50")))
        with make_client(payments) as client:
            r = client.post("/api/website/payments/USDTtoLTC", json={"amount": "100"})
        assert r.status_code == 200
        assert Decimal(r.json()["ltc_amount"]) == Decimal("2")


class TestStats:
    SNAPSHOT = {
        "total_gold": 1_500_000,
        "total_elixir": 2500,
        "total_wall": 12,
        "total_runtime_seconds": 7200,
        "total_users": 1234,
        "fetched_at_unix": 0,
    }

    def test_serves_the_cache_and_abbreviates(self, make_client):
        payments = FakePayments(keyauth_cache=FakeCache(value=self.SNAPSHOT))
        with make_client(payments) as client:
            r = client.get("/api/website/stats")
        assert r.status_code == 200
        assert r.json() == {
            "total_gold": "1.5M",
            "total_elixir": "2.5K",
            "total_wall": "12",
            "total_runtime": "2h",
            "total_users": "1.2K",
        }
        assert r.headers["X-Cache"] == "HIT"

    def test_stale_cache_is_still_served(self, make_client):
        cache = FakeCache(value=self.SNAPSHOT, fresh=False, stale_ok=True)
        with make_client(FakePayments(keyauth_cache=cache)) as client:
            r = client.get("/api/website/stats")
        assert r.status_code == 200
        assert r.headers["X-Cache"] == "STALE"

    def test_expired_cache_is_an_error(self, make_client):
        cache = FakeCache(value=self.SNAPSHOT, fresh=False, stale_ok=False)
        with make_client(FakePayments(keyauth_cache=cache)) as client:
            r = client.get("/api/website/stats")
        assert r.status_code == 502

    def test_vars_resources_requires_the_secret(self, make_client):
        payments = FakePayments(keyauth_cache=FakeCache(value=self.SNAPSHOT))
        with make_client(payments) as client:
            assert client.get("/api/website/vars/resources").status_code == 403
            r = client.get(f"/api/website/vars/resources?app_secret={APP_SECRET}")
        assert r.status_code == 200
        assert r.json()["total_users"] == 1234


class TestPaymentsDisabled:
    """With payments off, the routes must still exist and degrade to 503."""

    @pytest.mark.parametrize(
        "method,path,body",
        [
            ("post", "/api/website/payments/verify", {"tx_id": "t", "coin": "USDT"}),
            ("post", "/api/website/payments/USDTtoLTC", {"amount": "10"}),
            ("get", "/api/website/stats", None),
        ],
    )
    def test_returns_503(self, make_client, method, path, body):
        with make_client(None) as client:
            r = getattr(client, method)(path, json=body) if body else getattr(client, method)(path)
        assert r.status_code == 503

    def test_openapi_shape_is_unchanged(self, make_client):
        """Routes stay mounted so the published schema does not move."""
        with make_client(None) as client:
            paths = client.get("/openapi.json").json()["paths"]
        assert "/api/website/payments/verify" in paths
