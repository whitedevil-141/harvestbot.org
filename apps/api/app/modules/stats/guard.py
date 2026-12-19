"""Shared-secret guard for machine-to-machine routes (/vars/resources).

This is NOT admin authentication -- humans sign in through modules/auth. It is
kept for the one route the Discord bot / operator scripts call with a static
secret, and differs from its predecessor in three ways: the secret comes from
PAYMENT_APP_SECRET, comparison is constant-time, and an X-App-Secret header is
accepted so callers can move off ?app_secret= (query strings end up in logs).
A blank configured secret fails closed.
"""

from __future__ import annotations

import hmac

from fastapi import Depends, Header, HTTPException, Query, status

from app.core.config import Settings, get_settings


async def require_app_secret(
    app_secret: str | None = Query(default=None),
    x_app_secret: str | None = Header(default=None, alias="X-App-Secret"),
    settings: Settings = Depends(get_settings),
) -> None:
    expected = settings.payment_app_secret
    supplied = x_app_secret or app_secret or ""
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
