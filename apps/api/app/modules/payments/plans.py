"""Pricing plans — the single source of truth.

Two price lists exist side by side: the regular prices and the promo prices.
`PRICING_MODE` (promo | regular | both) decides which are currently accepted.
No amount appears in both lists, so "both" is a plain union.
"""

from __future__ import annotations

from decimal import Decimal

from app.core.config import get_settings

#: Regular price in USD -> license duration in days.
REGULAR_DAYS_MAP: dict[int, int] = {2: 7, 5: 15, 8: 30, 35: 3650}

#: Promo price in USD -> license duration in days (same durations, lower price).
PROMO_DAYS_MAP: dict[int, int] = {1: 7, 3: 15, 6: 30, 25: 3650}

#: Every price ever sold, regardless of the active mode.
DAYS_MAP: dict[int, int] = {**REGULAR_DAYS_MAP, **PROMO_DAYS_MAP}

#: A transfer arrives a little short after network fees, so each tier accepts
#: slightly under its nominal price.
_FEE_TOLERANCE = Decimal("0.2")


def active_days_map(mode: str | None = None) -> dict[int, int]:
    """Amount -> days for the accepted prices in `mode` (default: configured)."""
    mode = mode or get_settings().pricing_mode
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
