"""Request/response models for the reseller program."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from app.modules.resellers.wallets import PayoutMethod

PlanId = Literal["7d", "15d", "30d", "lifetime"]
Percent = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]
Status = Literal["active", "paused"]
PayoutStatus = Literal["requested", "paid", "rejected"]


def _blank_to_none(v: object) -> object:
    return (v.strip() or None) if isinstance(v, str) else v


def _discord_id(v: str | None) -> str | None:
    if v is not None and not re.fullmatch(r"[0-9]{15,21}", v):
        raise ValueError("must be a Discord user ID (15 to 21 digits), not a username")
    return v


# --- program ----------------------------------------------------------------


class PlanRate(BaseModel):
    plan_id: PlanId
    label: str
    price: int  # what the plan sells for right now
    rate_pct: float
    commission: float  # what one sale at that price earns


class ProgramOut(BaseModel):
    rates: list[PlanRate]
    min_payout: float
    configured: bool  # False until an admin has saved rates
    discord_ready: bool  # a bot token and server id are set


class ProgramIn(BaseModel):
    rates: dict[PlanId, Percent]
    min_payout: Decimal = Field(ge=1, le=100000, decimal_places=2)

    @field_validator("rates")
    @classmethod
    def _complete(cls, v: dict) -> dict:
        missing = set(PlanId.__args__) - set(v)
        if missing:
            raise ValueError(f"missing a rate for: {', '.join(sorted(missing))}")
        return v


# --- resellers --------------------------------------------------------------


class ResellerIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    code: str | None = Field(None, description="The ?ref= value. Made from the name when blank. Cannot change later.")
    discord_id: str | None = None
    rates: dict[PlanId, Percent] = Field(default_factory=dict, description="Only plans that differ from the default")
    note: str | None = Field(None, max_length=1000)

    _blank = field_validator("code", "discord_id", "note", mode="before")(_blank_to_none)
    _check_discord_id = field_validator("discord_id")(_discord_id)

    @field_validator("name", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v

    @field_validator("code")
    @classmethod
    def _code(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{2,31}", v):
            raise ValueError("use 3 to 32 letters, digits, - or _")
        return v


class ResellerPatch(BaseModel):
    """Only the fields that are sent change."""

    name: str | None = Field(None, min_length=1, max_length=80)
    status: Status | None = None
    discord_id: str | None = None
    rates: dict[PlanId, Percent] | None = None
    note: str | None = Field(None, max_length=1000)

    _blank = field_validator("discord_id", "note", mode="before")(_blank_to_none)
    _check_discord_id = field_validator("discord_id")(_discord_id)


class ResellerStats(BaseModel):
    referrals: int
    referrals_discord: int
    sales: int
    sales_amount: float
    earned: float
    paid_out: float
    requested: float  # reserved by the open payout request
    balance: float  # what can still be requested; negative if a paid-out sale was removed


class ResellerOut(BaseModel):
    id: str
    code: str
    name: str
    status: Status
    discord_id: str | None
    rates: list[PlanRate]
    custom_rates: dict[str, float]
    note: str | None
    referral_url: str
    invite_url: str | None
    created_at: datetime
    created_by: str | None
    stats: ResellerStats


class ResellerCreated(BaseModel):
    reseller: ResellerOut
    portal_url: str = Field(description="The partner's private page. Shown once: only a hash is stored.")
    invite_error: str | None = Field(None, description="Why the Discord invite could not be created, if it was not")


class PortalLinkOut(BaseModel):
    portal_url: str


class SaleOut(BaseModel):
    id: int
    created_at: datetime
    plan: str
    sale_amount: float
    rate_pct: float
    commission: float
    counted: bool  # False when the transaction was removed


class AdminSaleOut(SaleOut):
    reference_id: str
    discord_id: str | None
    username: str | None


class ReferralOut(BaseModel):
    discord_id: str
    username: str | None
    source: Literal["discord_invite", "website", "manual"]
    created_at: datetime


class PayoutOut(BaseModel):
    id: int
    amount: float
    method: PayoutMethod
    address: str
    status: PayoutStatus
    requested_at: datetime
    resolved_at: datetime | None
    tx_reference: str | None
    note: str | None


class AdminPayoutOut(PayoutOut):
    reseller_id: str
    reseller_name: str
    reseller_code: str
    requested_by: str | None  # the admin who opened it; None = the reseller asked
    resolved_by: str | None
    address_changed: bool  # differs from where the last paid payout went


class ResellerDetail(BaseModel):
    reseller: ResellerOut
    sales: list[AdminSaleOut]  # newest 100
    referrals: list[ReferralOut]  # newest 100
    payouts: list[AdminPayoutOut]
    payout_method: PayoutMethod | None
    payout_address: str | None


class ResellerListOut(BaseModel):
    items: list[ResellerOut]
    owed: float  # unpaid balances plus open requests
    open_payouts: int


# --- actions ----------------------------------------------------------------


class ReferralIn(BaseModel):
    discord_id: str
    _check_discord_id = field_validator("discord_id")(_discord_id)


class CreditSaleIn(BaseModel):
    reference_id: str = Field(min_length=1, max_length=128)

    @field_validator("reference_id", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


class PayoutIn(BaseModel):
    method: PayoutMethod
    address: str = Field(min_length=1, max_length=128)

    @field_validator("address", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


class PayoutPaidIn(BaseModel):
    tx_reference: str = Field(min_length=3, max_length=128, description="Transaction hash or Binance order id")

    @field_validator("tx_reference", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


class PayoutRejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500, description="Shown to the reseller")

    @field_validator("reason", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


class SyncOut(BaseModel):
    added: int


# --- partner page -----------------------------------------------------------


class PartnerOut(BaseModel):
    """What a reseller sees about themselves. No customer identities."""

    name: str
    code: str
    status: Status
    referral_url: str
    invite_url: str | None
    rates: list[PlanRate]
    min_payout: float
    stats: ResellerStats
    sales: list[SaleOut]
    payouts: list[PayoutOut]
    payout_method: PayoutMethod | None
    payout_address: str | None
