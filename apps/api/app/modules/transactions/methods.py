"""The payment methods the website offers, and how old free-text values map onto them.

Checkout takes four kinds of payment: USDT on TRON, Litecoin, Binance Pay and Binance
gift cards. Everything else is "OTHER". Manual entries must use one of these values;
historic rows keep whatever text they were stored with, and the overview groups them
through `canonical_method` so the dashboard never shows twenty spellings of one thing.
"""

from __future__ import annotations

from typing import Literal

PaymentMethod = Literal["TRX", "LTC", "BINANCE_PAY", "REDEEM", "OTHER"]

PAYMENT_METHODS: tuple[str, ...] = ("TRX", "LTC", "BINANCE_PAY", "REDEEM", "OTHER")

_ALIASES = {
    "TRX": "TRX",
    "TRON": "TRX",
    "TRC20": "TRX",
    "USDT_TRX": "TRX",
    "USDT_TRC20": "TRX",
    "LTC": "LTC",
    "LITECOIN": "LTC",
    "BINANCE_PAY": "BINANCE_PAY",
    "BINANCEPAY": "BINANCE_PAY",
    "REDEEM": "REDEEM",
    "GIFT": "REDEEM",
    "GIFT_CARD": "REDEEM",
    "GIFTCARD": "REDEEM",
    "BINANCE_GIFT_CARD": "REDEEM",
}


def canonical_method(raw: str | None) -> str:
    """Map any stored payment-method text to one of PAYMENT_METHODS."""
    if not raw:
        return "OTHER"
    key = "_".join(raw.replace("-", " ").replace("_", " ").upper().split())
    return _ALIASES.get(key, "OTHER")
