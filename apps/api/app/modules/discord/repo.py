"""Persistence for Discord users (table shared with the Discord bot)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.db.models import DiscordUser


async def upsert_user(db: AsyncSession, discord_id: str, username: str | None) -> None:
    user = await db.get(DiscordUser, discord_id)
    if user is None:
        db.add(DiscordUser(discord_id=discord_id, username=username))
    elif username is not None:
        user.username = username
    await db.commit()


async def user_exists(db: AsyncSession, discord_id: str) -> bool:
    row = await db.execute(select(DiscordUser.discord_id).where(DiscordUser.discord_id == discord_id).limit(1))
    return row.first() is not None


async def mark_paid(db: AsyncSession, discord_id: str) -> None:
    user = await db.get(DiscordUser, discord_id)
    if user is not None:
        user.paid = True
        user.paid_at = utcnow()
        await db.commit()
