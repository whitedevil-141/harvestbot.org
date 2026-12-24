"""Program-wide settings: the default commission per plan and the payout minimum.

One JSON row in app_settings. Until an admin sets the rates they are zero: how
much to pay partners is a business decision this code does not guess at.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting, Reseller
from app.modules.payments.plans import PLAN_IDS

KEY = "reseller_program"
DEFAULT_MIN_PAYOUT = Decimal("10")
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Program:
    rates: dict[str, Decimal]  # plan id -> percent
    min_payout: Decimal
    configured: bool = True  # False while nobody has saved it yet

    def rate_for(self, reseller: Reseller, plan: str) -> Decimal:
        own = (reseller.rates or {}).get(plan)
        return Decimal(str(own)) if own is not None else self.rates[plan]

    def as_dict(self) -> dict:
        return {"rates": {k: str(v) for k, v in self.rates.items()}, "min_payout": str(self.min_payout)}


async def read_program(db: AsyncSession) -> Program:
    row = await db.get(AppSetting, KEY)
    stored = json.loads(row.value) if row else {}
    rates = stored.get("rates", {})
    return Program(
        rates={plan: Decimal(rates.get(plan, "0")) for plan in PLAN_IDS},
        min_payout=Decimal(stored.get("min_payout", DEFAULT_MIN_PAYOUT)),
        configured=row is not None,
    )


async def write_program(db: AsyncSession, program: Program, actor_email: str) -> None:
    """Adds the change to the session; the caller commits."""
    value = json.dumps(program.as_dict())
    row = await db.get(AppSetting, KEY)
    if row is None:
        db.add(AppSetting(key=KEY, value=value, updated_by=actor_email))
    else:
        row.value = value
        row.updated_by = actor_email


def commission_on(sale: Decimal, rate_pct: Decimal) -> Decimal:
    return (sale * rate_pct / 100).quantize(CENT, rounding=ROUND_HALF_UP)
