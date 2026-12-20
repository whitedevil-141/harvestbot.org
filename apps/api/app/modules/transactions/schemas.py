"""Request/response models for the admin transaction endpoints."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.modules.transactions.methods import PaymentMethod

StatusFilter = Literal["active", "completed", "pending", "voided", "all"]
SortField = Literal["verified_at", "amount", "coin", "network", "status"]


class TransactionOut(BaseModel):
    id: int
    reference_id: str
    order_id: str | None
    transaction_id: str | None
    amount: float
    coin: str
    network: str | None
    key: str
    verified_at: datetime
    status: str
    source: str
    note: str | None
    created_by: str | None
    voided_at: datetime | None
    voided_by: str | None
    void_reason: str | None
    plan: str | None = None


class TransactionSummary(BaseModel):
    count: int
    revenue: float


class TransactionPage(BaseModel):
    items: list[TransactionOut]
    total: int
    page: int
    page_size: int
    summary: TransactionSummary


class ManualTransactionIn(BaseModel):
    reference_id: str = Field(min_length=1, max_length=128, description="Unique transaction / order reference")
    amount: Decimal = Field(gt=0, le=100000)
    coin: Literal["USDT", "LTC"] = "USDT"
    network: PaymentMethod = Field(description="One of the payment methods the website offers, or OTHER")
    key: str | None = Field(default=None, max_length=256, description="License key, if one was issued")
    note: str | None = Field(default=None, max_length=500)

    @field_validator("reference_id")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v

    @field_validator("network", mode="before")
    @classmethod
    def _method(cls, v: object) -> object:
        # "trx " and "trx" are the same choice; anything outside the list is rejected.
        return v.strip().upper() if isinstance(v, str) else v

    @field_validator("coin", mode="before")
    @classmethod
    def _upper(cls, v: object) -> object:
        return v.strip().upper() if isinstance(v, str) else v


class VoidIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("a reason is required")
        return v


class TopPlan(BaseModel):
    label: str
    count: int
    share_pct: float  # of all completed payments


class OverviewTotals(BaseModel):
    revenue: float
    count: int
    top_plan: TopPlan | None  # most sold plan, all time; None until a plan has sold
    this_month: float
    prev_month: float
    month_change_pct: float | None


class Breakdown(BaseModel):
    label: str
    count: int
    revenue: float


class SeriesPoint(BaseModel):
    bucket: date
    revenue: float
    count: int


class OverviewOut(BaseModel):
    period: str
    granularity: Literal["day", "month"]
    totals: OverviewTotals
    by_plan: list[Breakdown]
    by_coin: list[Breakdown]
    by_network: list[Breakdown]
    series: list[SeriesPoint]
