"""Request/response models for the payment endpoints.

Field aliases are preserved exactly as the gateway shipped them — live callers
send camelCase, snake_case and SCREAMING_CASE variants interchangeably, so
narrowing these would break clients silently.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import AliasChoices, BaseModel, Field, model_validator


class GlobalResourcesIn(BaseModel):
    total_gold: int
    total_elixir: int
    total_wall: int
    total_runtime_seconds: int


class GlobalResourcesOut(GlobalResourcesIn):
    total_users: int = 0


class USDTToLTCIn(BaseModel):
    amount: Decimal


class USDTToLTCOut(BaseModel):
    usdt_amount: Decimal = Decimal("0")
    ltc_amount: Decimal = Decimal("0")


#: Gift cards that may be combined into one payment.
MAX_GIFT_CARDS = 3


class VerifyPaymentIn(BaseModel):
    order_id: str | None = Field(default=None, validation_alias=AliasChoices("order_id", "orderId"))
    tx_id: str | None = Field(default=None, validation_alias=AliasChoices("tx_id", "txId", "TX_ID"))
    redeem_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("redeem_code", "redeemCode", "gift_code", "giftCode"),
    )
    redeem_codes: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("redeem_codes", "redeemCodes", "gift_codes", "giftCodes"),
        description=f"Up to {MAX_GIFT_CARDS} gift card codes whose values are summed.",
    )
    coin: str | None = Field(default=None, validation_alias=AliasChoices("coin", "Coin"))
    existing_username: str | None = Field(
        default=None,
        validation_alias=AliasChoices("existing_username", "existingUsername", "ExistingUsername"),
    )
    # Used only to credit a reseller. Typed loosely on purpose: a malformed value
    # is ignored, because it must never be the reason a payment is refused.
    discord_id: Any = Field(default=None, description="The buyer's Discord ID, if connected")
    ref: Any = Field(default=None, description="Reseller code the visitor arrived with")

    @model_validator(mode="after")
    def check_one_input(self):
        # Fold the single-code field into the list so downstream code only
        # deals with one shape. Blank entries are dropped, order is kept.
        merged = [c.strip() for c in [self.redeem_code, *(self.redeem_codes or [])] if c and c.strip()]
        if len(merged) > MAX_GIFT_CARDS:
            raise ValueError(f"At most {MAX_GIFT_CARDS} gift cards per payment")
        self.redeem_codes = merged or None

        methods = [
            bool(self.order_id),
            bool(self.redeem_codes),
            bool(self.tx_id or self.coin),
        ]
        count = sum(1 for m in methods if m)

        if count == 0:
            raise ValueError("One payment method required")
        if count > 1:
            raise ValueError("Only one payment method allowed")
        return self


class VerifyPaymentOut(BaseModel):
    status: str
    verified: bool
    amount: float
    plan_days: int | None = None
    key: str | None = None
    message: str | None = None

    order_id: str | None = None
    transaction_id: str | None = None
    tx_id: str | None = None
    redeem_code: str | None = None
    redeem_codes: list[str] | None = None
    coin: str | None = None
    existing_username: str | None = None


class AddManualTransactionIn(BaseModel):
    transaction_id: str = Field(..., min_length=1, description="Unique transaction ID")
    amount: float = Field(..., gt=0, description="Amount in USD")
    coin: str = Field(default="USDT", description="Cryptocurrency (USDT only)")
    network: str = Field(..., min_length=1, description="Blockchain network (e.g., Ethereum, Polygon)")
    key: str | None = Field(default=None, description="License key (optional)")

    @model_validator(mode="after")
    def validate_coin(self):
        if self.coin.upper() != "USDT":
            raise ValueError("Only USDT coin is supported for manual transactions")
        self.coin = "USDT"
        return self
