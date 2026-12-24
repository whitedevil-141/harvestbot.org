"""Pricing plans — the single source of truth.

Two price lists exist side by side: the regular prices and the promo prices.
`PRICING_MODE` (promo | regular | both) decides which are currently accepted.
No amount appears in both lists, so "both" is a plain union.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal, get_args

from app.core.config import get_settings

PricingMode = Literal["promo", "regular", "both"]
PRICING_MODES: tuple[str, ...] = get_args(PricingMode)

#: Regular price in USD -> license duration in days.
REGULAR_DAYS_MAP: dict[int, int] = {2: 7, 5: 15, 8: 30, 35: 3650}

#: Promo price in USD -> license duration in days (same durations, lower price).
PROMO_DAYS_MAP: dict[int, int] = {1: 7, 3: 15, 6: 30, 25: 3650}

#: Every price ever sold, regardless of the active mode.
DAYS_MAP: dict[int, int] = {**REGULAR_DAYS_MAP, **PROMO_DAYS_MAP}

#: A transfer arrives a little short after network fees, so each tier accepts
#: slightly under its nominal price.
_FEE_TOLERANCE = Decimal("0.2")


#: The mode an admin chose in the dashboard, or None to follow the environment.
#: A plain module value because the price helpers run both on the event loop and
#: in worker threads; reading a str is atomic and nothing else is shared. It is
#: kept current by `app.modules.settings.service.sync_pricing_mode`.
_runtime_mode: str | None = None


def set_runtime_mode(mode: str | None) -> None:
    global _runtime_mode
    if mode is not None and mode not in PRICING_MODES:
        raise ValueError(f"unknown pricing mode: {mode!r}")
    _runtime_mode = mode


def current_mode() -> str:
    """The pricing mode in force: the dashboard's choice, else PRICING_MODE."""
    return _runtime_mode or get_settings().pricing_mode


def active_days_map(mode: str | None = None) -> dict[int, int]:
    """Amount -> days for the accepted prices in `mode` (default: in force)."""
    mode = mode or current_mode()
    if mode == "promo":
        return PROMO_DAYS_MAP
    if mode == "regular":
        return REGULAR_DAYS_MAP
    if mode == "both":
        return DAYS_MAP
    raise ValueError(f"unknown pricing mode: {mode!r}")


def adjust_amount(amount_usdt: Decimal, mode: str | None = None) -> Decimal:
    """Snap a received amount down to the tier it paid for.

    Returns 0 below the smallest tier, which every caller treats as "no valid
    payment" rather than "a payment of zero".
    """
    for price in sorted(active_days_map(mode), reverse=True):
        if amount_usdt >= Decimal(price) - _FEE_TOLERANCE:
            return Decimal(price)
    return Decimal("0")


def plan_days(amount_usdt: Decimal | int, mode: str | None = None) -> int:
    """License days for a tier amount, or 0 if it is not an accepted tier."""
    return active_days_map(mode).get(int(amount_usdt), 0)


#: Display names for each license length, for the admin dashboard.
PLAN_LABELS: dict[int, str] = {7: "Weekly", 15: "Bi-Weekly", 30: "Monthly", 3650: "Lifetime"}
PLAN_ORDER: tuple[str, ...] = ("Weekly", "Bi-Weekly", "Monthly", "Lifetime")


def plan_label(amount: Decimal | int | float) -> str | None:
    """Plan name for a price point under either price list, else None."""
    days = DAYS_MAP.get(int(amount))
    return PLAN_LABELS.get(days) if days else None


#: Storefront ids, in display order. They match the ids the website uses.
_PLAN_IDS: dict[int, str] = {7: "7d", 15: "15d", 30: "30d", 3650: "lifetime"}


#: The same ids, for code that keys something by plan (reseller commission rates).
PLAN_IDS: tuple[str, ...] = tuple(_PLAN_IDS.values())


def plan_id(amount: Decimal | int | float) -> str | None:
    """Storefront plan id for a price point under either price list, else None."""
    days = DAYS_MAP.get(int(amount))
    return _PLAN_IDS.get(days) if days else None


def plan_name(plan: str) -> str:
    """Display name for a storefront plan id."""
    return next((PLAN_LABELS[days] for days, pid in _PLAN_IDS.items() if pid == plan), plan)


def price_list(mode: str) -> list[dict]:
    """Every plan with the price a customer is shown under `mode`.

    `price` is what is charged; `original_price` is the regular price. Under
    "both" the lower (promo) price is shown, since either one is accepted.
    """
    regular = {days: price for price, days in REGULAR_DAYS_MAP.items()}
    promo = {days: price for price, days in PROMO_DAYS_MAP.items()}
    out = []
    for days, plan_id in _PLAN_IDS.items():
        price = regular[days] if mode == "regular" else promo[days]
        out.append(
            {
                "id": plan_id,
                "label": PLAN_LABELS[days],
                "days": days,
                "price": price,
                "original_price": regular[days],
                "on_sale": price < regular[days],
            }
        )
    return out
