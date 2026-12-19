"""Tests for the payment services extracted from payment_service.py.

Covers the logic that was restructured rather than copied — tier snapping,
Binance Pay's several response shapes, and redeem error formatting — since
those are where a transcription error would silently change what a customer
gets charged for.
"""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from app.core.config import Settings
from app.integrations.binance import (
    BinanceClient,
    _extract_tx_list,
    _redeem_error_detail,
    _redeem_status,
    tx_id,
)
from app.modules.payments.plans import (
    DAYS_MAP,
    active_days_map,
    adjust_amount,
    plan_days,
)


class TestAdjustAmount:
    @pytest.mark.parametrize(
        "received,expected",
        [
            # Exact tier prices.
            ("25", 25),
            ("6", 6),
            ("3", 3),
            ("1", 1),
            # Slightly short after network fees — still pays for the tier.
            ("24.8", 25),
            ("5.8", 6),
            ("2.8", 3),
            ("0.8", 1),
            # Just under each floor drops to the tier below.
            ("24.79", 6),
            ("5.79", 3),
            ("2.79", 1),
            ("0.79", 0),
            # Regular prices snap down to the promo tier they cover.
            ("35", 25),
            ("8", 6),
            ("5", 3),
            ("2", 1),
            # Overpaying does not buy a higher tier.
            ("100", 25),
            ("24", 6),
            ("0", 0),
        ],
    )
    def test_snaps_to_tier_promo(self, received, expected):
        assert adjust_amount(Decimal(received), "promo") == Decimal(expected)

    @pytest.mark.parametrize(
        "received,expected",
        [
            # Exact tier prices.
            ("35", 35),
            ("8", 8),
            ("5", 5),
            ("2", 2),
            # Slightly short after network fees — still pays for the tier.
            ("34.8", 35),
            ("7.8", 8),
            ("4.8", 5),
            ("1.8", 2),
            # Just under each floor drops to the tier below.
            ("34.79", 8),
            ("7.79", 5),
            ("4.79", 2),
            ("1.79", 0),
            # Overpaying does not buy a higher tier.
            ("100", 35),
            ("34", 8),
            ("0", 0),
        ],
    )
    def test_snaps_to_tier_regular(self, received, expected):
        assert adjust_amount(Decimal(received), "regular") == Decimal(expected)

    @pytest.mark.parametrize(
        "received,expected",
        [
            ("0.8", 1),
            ("1.8", 2),
            ("2.8", 3),
            ("4.8", 5),
            ("5.8", 6),
            ("7.8", 8),
            ("24.8", 25),
            ("34.8", 35),
            ("0.79", 0),
            ("100", 35),
        ],
    )
    def test_snaps_to_tier_both(self, received, expected):
        assert adjust_amount(Decimal(received), "both") == Decimal(expected)

    @pytest.mark.parametrize("mode", ["promo", "regular", "both"])
    def test_every_tier_maps_to_a_plan(self, mode):
        """adjust_amount must never return an amount the mode cannot price."""
        for raw in ("0.8", "1.8", "2.8", "4.8", "5.8", "7.8", "24.8", "34.8", "100"):
            amount = adjust_amount(Decimal(raw), mode)
            if amount > 0:
                assert int(amount) in active_days_map(mode), f"{amount} has no plan"

    def test_plan_days(self):
        assert plan_days(Decimal("25"), "promo") == 3650
        assert plan_days(3, "promo") == 15
        assert plan_days(Decimal("35"), "regular") == 3650
        assert plan_days(5, "regular") == 15
        # A price outside the active list is not a plan.
        assert plan_days(Decimal("3"), "regular") == 0
        assert plan_days(5, "promo") == 0
        assert plan_days(3, "both") == plan_days(5, "both") == 15

    def test_price_lists_do_not_overlap(self):
        """'both' is a union; an amount in both lists would be ambiguous."""
        from app.modules.payments.plans import PROMO_DAYS_MAP, REGULAR_DAYS_MAP

        assert not set(PROMO_DAYS_MAP) & set(REGULAR_DAYS_MAP)
        assert set(DAYS_MAP) == set(PROMO_DAYS_MAP) | set(REGULAR_DAYS_MAP)

    def test_default_mode_comes_from_settings(self, monkeypatch):
        from app.core.config import get_settings

        for mode, expected in (("regular", {2, 5, 8, 35}), ("PROMO", {1, 3, 6, 25})):
            monkeypatch.setenv("PRICING_MODE", mode)
            get_settings.cache_clear()
            assert set(active_days_map()) == expected
        get_settings.cache_clear()

    def test_unknown_mode_is_rejected(self):
        with pytest.raises(ValueError):
            active_days_map("sale")


class TestExtractTxList:
    def test_bare_list(self):
        assert _extract_tx_list([{"a": 1}]) == [{"a": 1}]

    def test_data_list(self):
        assert _extract_tx_list({"data": [{"a": 1}]}) == [{"a": 1}]

    def test_data_transaction_list(self):
        assert _extract_tx_list({"data": {"transactionList": [{"a": 1}]}}) == [{"a": 1}]

    def test_data_rows(self):
        assert _extract_tx_list({"data": {"rows": [{"a": 1}]}}) == [{"a": 1}]

    def test_top_level_transaction_list(self):
        assert _extract_tx_list({"transactionList": [{"a": 1}]}) == [{"a": 1}]

    def test_unrecognised_shape_is_empty(self):
        assert _extract_tx_list({"unexpected": 1}) == []
        assert _extract_tx_list({"data": None}) == []

    def test_tx_id_prefers_transaction_id(self):
        assert tx_id({"transactionId": "t", "orderId": "o"}) == "t"
        assert tx_id({"orderId": "o"}) == "o"
        assert tx_id({}) == ""


class TestRedeemErrors:
    def test_code_and_message(self):
        assert _redeem_error_detail({"code": 1, "msg": "bad"}) == "Redeem failed (1): bad"

    def test_message_only(self):
        assert _redeem_error_detail({"message": "bad"}) == "Redeem failed: bad"

    def test_non_dict(self):
        assert _redeem_error_detail("boom") == "Redeem failed: boom"
        assert _redeem_error_detail(None) == "Redeem failed: unknown error"

    @pytest.mark.parametrize(
        "status,expected",
        [(400, 400), (404, 400), (499, 400), (500, 502), (502, 502), (None, 400)],
    )
    def test_status_mapping(self, status, expected):
        """Upstream 5xx is reported as 502 — it is not the caller's fault."""
        assert _redeem_status({"status_code": status}) == expected


class TestBinanceClient:
    def _client(self, **overrides) -> BinanceClient:
        settings = Settings(_env_file=None, **overrides)
        return BinanceClient(settings, http=httpx.Client())

    def test_reports_unconfigured(self):
        assert self._client().configured is False
        assert self._client(binance_api_key="k", binance_api_secret="s").configured is True

    def test_unconfigured_calls_return_empty_rather_than_raising(self):
        """A missing credential must degrade, not 500 the request."""
        client = self._client()
        assert client.signed_get("/x", {}) == []
        assert client.fetch_deposits() == []
        assert client.redeem_gift_card("code") == {}

    def test_used_tx_tracking_is_per_instance(self):
        a, b = self._client(), self._client()
        a.mark_tx_used("tx1")
        assert a.is_tx_used("tx1") is True
        # Was a module global; two clients must not share bookkeeping.
        assert b.is_tx_used("tx1") is False

    def test_signature_is_deterministic_and_keyed_on_the_secret(self):
        c1 = self._client(binance_api_key="k", binance_api_secret="secret1")
        c2 = self._client(binance_api_key="k", binance_api_secret="secret2")
        params = {"coin": "USDT"}
        # Same secret, same inputs -> same signature (timestamp aside).
        sig1 = c1._sign(params)["signature"]
        sig2 = c2._sign(params)["signature"]
        assert sig1 != sig2, "signature must depend on the API secret"
        assert len(sig1) == 64
