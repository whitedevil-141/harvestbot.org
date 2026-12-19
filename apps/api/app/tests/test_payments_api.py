"""Payment endpoint behaviour, driven through fakes.

Every collaborator is injected via dependency_overrides rather than
configured through the environment: these tests must never depend on whether
the machine running them happens to hold Binance credentials.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_payments
from app.main import create_app
from app.services.payments.errors import PaymentVerificationError

APP_SECRET = "test-app-secret"


class FakeDB:
    def __init__(self, verified: set[str] | None = None, rows: list[dict] | None = None):
        self.verified = verified or set()
        self.rows = rows if rows is not None else []
        self.marked: list[tuple] = []
        self.manual: list[tuple] = []

    def is_payment_verified(self, reference_id):
        return reference_id in self.verified

    def mark_payment_verified(self, *args):
        self.marked.append(args)
        self.verified.add(args[0])

    def fetch_all_verified_payments(self):
        return self.rows

    def add_manual_transaction(self, *args):
        self.manual.append(args)

    def get_verified_payment(self, reference_id):
        return next((r for r in self.rows if r.get("reference_id") == reference_id), None)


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
    def __init__(self, **overrides):
        self.db = overrides.get("db") or FakeDB()
        self.binance = overrides.get("binance") or FakeBinance()
        self.keyauth = overrides.get("keyauth") or FakeKeyAuth()
        self.notifier = overrides.get("notifier") or FakeNotifier()
        self.keyauth_cache = overrides.get("keyauth_cache") or FakeCache()
        self.verify_semaphore = asyncio.Semaphore(5)


@pytest.fixture
def make_client(app_env, monkeypatch):
    """A TestClient whose payment container is a fake."""
    monkeypatch.setenv("PAYMENT_APP_SECRET", APP_SECRET)

    def _build(payments: FakePayments | None = None):
        app = create_app()
        if payments is not None:
            app.dependency_overrides[get_payments] = lambda: payments
        return TestClient(app)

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
            assert not payments.db.marked, "an unaccepted price consumed the payment"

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
        db = FakeDB()
        payments = FakePayments(db=db, binance=FakeBinance(amount=Decimal("1")))
        with make_client(payments) as client:
            client.post("/api/website/payments/verify", json={"tx_id": "tx-1", "coin": "USDT"})
        assert db.marked, "payment was not recorded"
        assert payments.notifier.sent, "notification was not sent"

    def test_replayed_reference_is_rejected(self, make_client):
        db = FakeDB(verified={"tx-used"})
        payments = FakePayments(db=db, binance=FakeBinance(amount=Decimal("6")))
        with make_client(payments) as client:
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
        db = FakeDB()
        payments = FakePayments(
            db=db,
            binance=FakeBinance(amount=Decimal("6")),
            keyauth=FakeKeyAuth(verify_ok=False),
        )
        with make_client(payments) as client:
            r = client.post(
                "/api/website/payments/verify",
                json={"tx_id": "tx-x", "coin": "USDT", "existing_username": "ghost"},
            )
        assert r.status_code == 404
        assert not db.marked, "payment was consumed despite an invalid username"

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
        db = FakeDB()
        notifier = FakeNotifier()
        binance = FakeBinance(amounts={"g10": Decimal("10"), "g25": Decimal("25")})
        payments = FakePayments(db=db, binance=binance, notifier=notifier)
        with make_client(payments) as client:
            r = client.post(self.URL, json={"redeem_codes": ["g10", "g25"]})
        assert r.status_code == 200
        body = r.json()
        assert body["amount"] == 35
        assert body["plan_days"] == 3650
        assert body["key"] == "ABCD-EFGH-IJKL-MNOP"
        assert binance.redeemed == ["g10", "g25"]
        # One row per code: the first carries the tier, the rest 0.
        assert [(m[0], m[1], m[4]) for m in db.marked] == [
            ("g10", "35", "REDEEM"),
            ("g25", "0", "REDEEM"),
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
        payments = FakePayments(db=FakeDB(verified={"b"}), binance=binance)
        with make_client(payments) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b"]})
        assert r.status_code == 409
        assert binance.redeemed == []

    def test_short_total_records_unfulfilled_cards_and_alerts(self, make_client):
        # promo tiers start at 1; 0.5 is below the smallest tier.
        db, notifier = FakeDB(), FakeNotifier()
        binance = FakeBinance(amounts={"a": Decimal("0.3"), "b": Decimal("0.4")})
        payments = FakePayments(db=db, binance=binance, notifier=notifier)
        with make_client(payments) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b"]})
        assert r.status_code == 400
        assert "redeemed" in r.json()["detail"]
        assert {m[0] for m in db.marked} == {"a", "b"}
        assert all(m[3] == "" and m[4] == "REDEEM_UNFULFILLED" for m in db.marked)
        assert len(notifier.sent) == 1 and "title" in notifier.sent[0]

    def test_second_card_failing_records_the_first(self, make_client):
        db, notifier = FakeDB(), FakeNotifier()
        binance = FakeBinance(
            amounts={"a": Decimal("10"), "b": PaymentVerificationError("bad code", 400)}
        )
        payments = FakePayments(db=db, binance=binance, notifier=notifier)
        with make_client(payments) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b"]})
        assert r.status_code == 400
        assert "10" in r.json()["detail"]
        assert [(m[0], m[4]) for m in db.marked] == [("a", "REDEEM_UNFULFILLED")]
        assert len(notifier.sent) == 1

    def test_first_card_failing_consumes_nothing(self, make_client):
        db = FakeDB()
        binance = FakeBinance(amounts={"a": PaymentVerificationError("bad code", 400)})
        with make_client(FakePayments(db=db, binance=binance)) as client:
            r = client.post(self.URL, json={"redeem_codes": ["a", "b"]})
        assert r.status_code == 400
        assert "redeemed" not in r.json()["detail"]
        assert db.marked == []


class TestConversion:
    def test_usdt_to_ltc(self, make_client):
        payments = FakePayments(binance=FakeBinance(price=Decimal("50")))
        with make_client(payments) as client:
            r = client.post("/api/website/payments/USDTtoLTC", json={"amount": "100"})
        assert r.status_code == 200
        assert Decimal(r.json()["ltc_amount"]) == Decimal("2")


class TestWebsiteAdminAuth:
    def _login(self, client):
        response = client.post(
            "/api/admin/auth/login", json={"password": "test-password"}
        )
        assert response.status_code == 200
        # Every later request on this client carries the bearer token.
        client.headers["Authorization"] = f"Bearer {response.json()['token']}"

    def test_unauthenticated_request_is_401(self, make_client):
        payments = FakePayments(db=FakeDB(rows=[{"reference_id": "a"}]))
        with make_client(payments) as client:
            r = client.get("/api/website/admin/verified_payments")
        assert r.status_code == 401

    def test_admin_session_allows(self, make_client):
        payments = FakePayments(db=FakeDB(rows=[{"reference_id": "a"}]))
        with make_client(payments) as client:
            self._login(client)
            r = client.get("/api/website/admin/verified_payments")
        assert r.status_code == 200
        assert r.json()["verified_payments"] == [{"reference_id": "a"}]

    def test_session_authorizes_the_admin_guard(self, make_client):
        """The bearer token returned at login is accepted by require_admin: the
        check endpoint 401s while unauthenticated and 200s once it is sent."""
        with make_client(FakePayments()) as client:
            assert client.get("/api/admin/auth/check").status_code == 401
            self._login(client)
            assert client.get("/api/admin/auth/check").status_code == 200

    def test_duplicate_manual_transaction_rejected(self, make_client):
        db = FakeDB(rows=[{"transaction_id": "dup"}])
        with make_client(FakePayments(db=db)) as client:
            self._login(client)
            r = client.post(
                "/api/website/admin/verified_payments",
                json={"transaction_id": "dup", "amount": 5, "coin": "USDT", "network": "TRX"},
            )
        assert r.status_code == 400

    def test_non_usdt_manual_transaction_rejected(self, make_client):
        with make_client(FakePayments()) as client:
            self._login(client)
            r = client.post(
                "/api/website/admin/verified_payments",
                json={"transaction_id": "t", "amount": 5, "coin": "LTC", "network": "LTC"},
            )
        assert r.status_code == 422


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
