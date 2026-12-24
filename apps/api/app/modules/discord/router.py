"""Discord OAuth: /api/auth/discord/*"""

from __future__ import annotations

import urllib.parse

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.container import PaymentContainer, get_payments
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.session import get_session
from app.modules.discord import repo
from app.modules.resellers.attribution import record_login

log = get_logger(__name__)

router = APIRouter(prefix="/auth/discord", tags=["discord"])


def _normalize_redirect_uri(uri: str) -> str:
    """Strip insignificant trailing slashes before comparing redirect URIs."""
    return uri.rstrip("/")


def resolve_redirect_uri(incoming: str | None, settings: Settings) -> str:
    """Pin the redirect URI to configuration.

    An attacker-supplied redirect_uri is how OAuth codes get exfiltrated, so a
    mismatch against the configured value is rejected rather than honoured.
    A trailing slash is treated as insignificant because it is the most common
    source of accidental mismatch between the frontend and configuration.
    """
    configured = (settings.discord_redirect_uri or "").strip()
    incoming = (incoming or "").strip()

    if configured and incoming:
        if _normalize_redirect_uri(incoming) != _normalize_redirect_uri(configured):
            log.warning(
                "discord redirect_uri mismatch",
                extra={"extra": {"configured": configured, "incoming": incoming}},
            )
            raise HTTPException(400, "redirect_uri mismatch")
        # Use the configured value verbatim so the token exchange matches
        # exactly what Discord saw on the authorize request.
        return configured
    if configured:
        return configured
    if incoming:
        log.warning("DISCORD_REDIRECT_URI not set; trusting request redirect_uri")
        return incoming
    raise HTTPException(500, "Discord redirect URI not configured")


@router.get("/login")
async def discord_login(settings: Settings = Depends(get_settings)) -> dict:
    if not settings.discord_client_id:
        raise HTTPException(500, "Discord OAuth not configured")
    if not settings.discord_redirect_uri:
        raise HTTPException(500, "Discord redirect URI not configured")

    params = {
        "client_id": settings.discord_client_id,
        "response_type": "code",
        "redirect_uri": settings.discord_redirect_uri,
        "scope": "identify guilds.join",
    }
    return {"url": f"https://discord.com/oauth2/authorize?{urllib.parse.urlencode(params)}"}


@router.get("/callback")
async def discord_callback(
    code: str,
    redirect_uri: str | None = None,
    ref: str | None = None,
    settings: Settings = Depends(get_settings),
    payments: PaymentContainer = Depends(get_payments),
    db: AsyncSession = Depends(get_session),
) -> dict:
    if not settings.discord_client_id or not settings.discord_client_secret:
        raise HTTPException(500, "Discord OAuth not configured")

    resolved = resolve_redirect_uri(redirect_uri, settings)
    # The shared pool; the original opened a fresh client per callback.
    http = payments.http_async
    api = settings.discord_api_base

    token_res = await http.post(
        f"{api}/oauth2/token",
        data={
            "client_id": settings.discord_client_id,
            "client_secret": settings.discord_client_secret,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": resolved,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    try:
        token_json = token_res.json()
    except ValueError:
        token_json = {}

    if token_res.status_code != 200 or "access_token" not in token_json:
        detail = token_json.get("error_description") or token_json.get("error") or token_res.text
        log.error("discord token exchange failed", extra={"extra": {"detail": str(detail)}})
        raise HTTPException(400, "Token exchange failed")

    access_token = token_json["access_token"]

    user_res = await http.get(f"{api}/users/@me", headers={"Authorization": f"Bearer {access_token}"})
    user_data = user_res.json()
    discord_id = user_data["id"]
    username = user_data.get("username") or user_data.get("global_name")

    try:
        await repo.upsert_user(db, discord_id, username)
    except Exception:  # noqa: BLE001
        log.exception("failed to upsert discord user")
        raise HTTPException(500, "Failed to save Discord user")

    await http.put(
        f"{api}/guilds/{settings.discord_guild_id}/members/{discord_id}",
        json={"access_token": access_token},
        headers={
            "Authorization": f"Bot {settings.discord_bot_token}",
            "Content-Type": "application/json",
        },
    )

    # The identity is proven here, so a reseller's ?ref= can be written down now
    # rather than hoping the same browser still carries it at checkout.
    await record_login(payments, discord_id, username, ref)

    return {
        "status": "connected",
        "discord_id": discord_id,
        "name": user_data.get("global_name"),
        "avatar": user_data.get("avatar"),
    }
