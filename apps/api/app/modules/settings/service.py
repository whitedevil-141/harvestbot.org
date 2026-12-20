"""Settings an admin can change from the dashboard.

Today that is the pricing mode (promo | regular | both). The stored value wins
over the PRICING_MODE environment variable, which stays as the default for a
database that has never been told otherwise.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.base import aware
from app.db.models import AppSetting
from app.modules.audit import service as audit
from app.modules.payments import plans

if TYPE_CHECKING:
    from app.modules.auth.deps import AdminContext

log = get_logger(__name__)

PRICING_KEY = "pricing_mode"

#: How long a running instance trusts what it last read. A change made on one
#: instance reaches the others within this window; the instance that took the
#: change applies it immediately.
SYNC_TTL_SECONDS = 10.0
_last_sync = 0.0


@dataclass(frozen=True)
class PricingState:
    mode: str
    source: str  # "dashboard" when an admin set it, else "environment"
    env_default: str
    updated_at: datetime | None
    updated_by: str | None


def _valid(value: str | None) -> str | None:
    return value if value in plans.PRICING_MODES else None


async def read_pricing(db: AsyncSession) -> PricingState:
    env_default = get_settings().pricing_mode
    row = await db.get(AppSetting, PRICING_KEY)
    stored = _valid(row.value) if row else None
    if row and stored is None:
        # A hand-edited row must not take checkout down; fall back and say so.
        log.warning("ignoring invalid stored pricing mode", extra={"extra": {"value": row.value[:20]}})
    return PricingState(
        mode=stored or env_default,
        source="dashboard" if stored else "environment",
        env_default=env_default,
        updated_at=aware(row.updated_at) if row and stored else None,
        updated_by=row.updated_by if row and stored else None,
    )


async def set_pricing_mode(
    db: AsyncSession, ctx: AdminContext, mode: str, reason: str | None
) -> tuple[PricingState, str]:
    """Store `mode`. Returns the new state and the mode it replaced.

    Re-applying the current mode changes nothing and writes no audit entry.
    """
    before = await read_pricing(db)
    if before.mode == mode and before.source == "dashboard":
        return before, before.mode

    row = await db.get(AppSetting, PRICING_KEY)
    if row is None:
        db.add(AppSetting(key=PRICING_KEY, value=mode, updated_by=ctx.user.email))
    else:
        row.value = mode
        row.updated_by = ctx.user.email
    audit.record(
        db,
        action="settings.pricing_mode.update",
        actor_id=ctx.user.id,
        actor_email=ctx.user.email,
        entity_type="setting",
        entity_id=PRICING_KEY,
        reason=reason,
        before={"mode": before.mode, "source": before.source},
        after={"mode": mode, "source": "dashboard"},
        ip=ctx.ip,
    )
    await db.commit()

    # Apply to this process now; the next verify must not use the old prices.
    plans.set_runtime_mode(mode)
    global _last_sync
    _last_sync = time.monotonic()
    return await read_pricing(db), before.mode


async def sync_pricing_mode(sessionmaker: async_sessionmaker[AsyncSession] | None, *, force: bool = False) -> None:
    """Bring this process's price list in line with the database.

    Cheap to call on every request: it reads at most once per SYNC_TTL_SECONDS.
    A database failure keeps the last known mode rather than failing checkout.
    """
    global _last_sync
    if sessionmaker is None:
        return
    now = time.monotonic()
    if not force and now - _last_sync < SYNC_TTL_SECONDS:
        return
    try:
        async with sessionmaker() as db:
            row = await db.scalar(select(AppSetting).where(AppSetting.key == PRICING_KEY))
        plans.set_runtime_mode(_valid(row.value) if row else None)
        _last_sync = now
    except Exception:  # noqa: BLE001
        # Includes "table does not exist" before the migration has run. Count it
        # as a sync so this logs once per window, not once per request.
        _last_sync = now
        log.exception("could not refresh pricing mode; keeping the last known value")
