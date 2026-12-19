"""Payment webhook: /api/payment/webhook"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.container import PaymentContainer, get_payments
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.session import get_session
from app.modules.discord import repo

log = get_logger(__name__)

router = APIRouter(prefix="/payment", tags=["webhook"])


async def assign_premium(
    discord_id: str, settings: Settings, payments: PaymentContainer
) -> None:
    await payments.http_async.put(
        f"{settings.discord_api_base}/guilds/{settings.discord_guild_id}"
        f"/members/{discord_id}/roles/{settings.discord_premium_role_id}",
        headers={"Authorization": f"Bot {settings.discord_bot_token}"},
    )


@router.post("/webhook")
async def payment_webhook(
    data: dict,
    settings: Settings = Depends(get_settings),
    payments: PaymentContainer = Depends(get_payments),
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Grant the premium role after an off-platform purchase.

    NOTE: this endpoint verifies no signature — it trusts any caller that
    supplies a discord_id already present in the database. That is the
    behaviour it shipped with and is preserved here, but it means anyone who
    learns a registered Discord id can grant themselves the role. Worth
    closing with a shared secret or provider signature check.
    """
    discord_id = data.get("discord_id")
    if not discord_id:
        raise HTTPException(400, "Invalid user")

    exists = await repo.user_exists(db, discord_id)
    if not exists:
        raise HTTPException(400, "Invalid user")

    await assign_premium(discord_id, settings, payments)

    try:
        await repo.mark_paid(db, discord_id)
    except Exception:  # noqa: BLE001
        log.exception("failed to mark discord user paid")
        raise HTTPException(500, "Failed to update Discord user")

    return {"status": "role assigned"}
