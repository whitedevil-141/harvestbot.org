from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class PlanPriceOut(BaseModel):
    id: str
    label: str
    days: int
    price: int
    original_price: int
    on_sale: bool


class PricingModeOption(BaseModel):
    mode: Literal["promo", "regular", "both"]
    label: str
    description: str
    prices: list[int]


class PricingOut(BaseModel):
    mode: Literal["promo", "regular", "both"]
    source: Literal["dashboard", "environment"]
    env_default: Literal["promo", "regular", "both"]
    updated_at: datetime | None
    updated_by: str | None
    plans: list[PlanPriceOut]
    options: list[PricingModeOption]


class PricingIn(BaseModel):
    mode: Literal["promo", "regular", "both"]
    reason: str | None = Field(None, max_length=500)


class PublicPricingOut(BaseModel):
    """What the storefront needs to show prices that match what is accepted."""

    mode: Literal["promo", "regular", "both"]
    plans: list[PlanPriceOut]
