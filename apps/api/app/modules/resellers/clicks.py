"""Counting clicks on reseller links.

The website reports a click; the API adds it to that day's total. A discord.gg
link opens Discord directly and cannot be counted, so partners share the site's
/join page, which reports the click and forwards to the invite.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.db.models import Reseller, ResellerClicks
from app.modules.resellers.attribution import has_code

log = logging.getLogger(__name__)


async def _count(db: AsyncSession, reseller_id: str, link: str, new_visitor: bool) -> None:
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    row = dialect.insert(ResellerClicks).values(
        reseller_id=reseller_id, day=utcnow().date(), link=link, clicks=1, visitors=int(new_visitor)
    )
    # One statement, so clicks arriving together are all counted.
    await db.execute(
        row.on_conflict_do_update(
            index_elements=["reseller_id", "day", "link"],
            set_={
                "clicks": ResellerClicks.clicks + 1,
                "visitors": ResellerClicks.visitors + row.excluded.visitors,
            },
        )
    )
    await db.commit()


async def click(db: AsyncSession, code: str, link: str, new_visitor: bool) -> str | None:
    """Count a click. Returns the reseller's current invite code, or None if
    the code is nobody's."""
    resellers = (await db.scalars(select(Reseller).where(Reseller.discord_invite_code.is_not(None)))).all()
    reseller = next((r for r in resellers if has_code(r, code)), None)
    if reseller is None:
        return None
    invite = reseller.discord_invite_code
    try:
        await _count(db, reseller.id, link, new_visitor)
    except Exception:  # noqa: BLE001
        # A lost count must not keep someone out of the server.
        log.exception("could not count a reseller click")
    return invite


async def history(db: AsyncSession, reseller_id: str, days: int) -> dict:
    """One reseller's clicks for the last `days` UTC days, today included,
    oldest first. Days without clicks are filled with zeros."""
    last = utcnow().date()
    first = last - timedelta(days=days - 1)
    rows = await db.execute(
        select(
            ResellerClicks.day,
            ResellerClicks.link,
            func.sum(ResellerClicks.clicks),
            func.sum(ResellerClicks.visitors),
        )
        .where(ResellerClicks.reseller_id == reseller_id, ResellerClicks.day >= first, ResellerClicks.day <= last)
        .group_by(ResellerClicks.day, ResellerClicks.link)
    )
    blank = {"clicks_website": 0, "visitors_website": 0, "clicks_discord": 0, "visitors_discord": 0}
    daily = {first + timedelta(days=i): {"day": first + timedelta(days=i), **blank} for i in range(days)}
    for day, link, clicks, visitors in rows:
        entry = daily.get(day)
        if entry is not None:
            entry[f"clicks_{link}"] += int(clicks)
            entry[f"visitors_{link}"] += int(visitors)
    totals = {name: sum(entry[name] for entry in daily.values()) for name in blank}
    return {"days": days, **totals, "daily": list(daily.values())}
