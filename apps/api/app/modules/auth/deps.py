"""FastAPI dependencies that guard the admin surface.

`require_admin` is the only way an admin route authenticates. For anything but
a safe method it also enforces two CSRF defences:

* the request's Origin (when the browser sends one) must be an allowed origin;
* an X-CSRF-Token header must match the token stored with the session
  (synchronizer-token pattern -- the token is delivered in the JSON body of
  /login and /me, never in a cookie, so a cross-site page cannot read or
  forge it).
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.net import client_ip
from app.db.models import AdminSession, AdminUser
from app.db.session import get_session
from app.modules.auth import service

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "X-CSRF-Token"


@dataclass
class AdminContext:
    user: AdminUser
    session: AdminSession
    ip: str


def check_origin(request: Request, settings: Settings) -> None:
    """Reject a browser request that comes from somewhere we don't serve.

    Absent Origin (curl, server-to-server) passes: those clients can't be
    driven by a victim's browser, and still need the CSRF token.
    """
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in settings.cors_origin_list:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Origin not allowed")


async def optional_admin(
    request: Request,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> AdminContext | None:
    token = request.cookies.get(settings.session_cookie_name)
    resolved = await service.resolve_session(db, settings, token)
    if resolved is None:
        return None
    session, user = resolved
    return AdminContext(user=user, session=session, ip=client_ip(request))


async def require_admin(
    request: Request,
    ctx: AdminContext | None = Depends(optional_admin),
    settings: Settings = Depends(get_settings),
) -> AdminContext:
    if ctx is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Not authenticated",
            headers={"WWW-Authenticate": "Cookie"},
        )
    if request.method not in SAFE_METHODS:
        check_origin(request, settings)
        supplied = request.headers.get(CSRF_HEADER, "")
        if not supplied or not hmac.compare_digest(supplied, ctx.session.csrf_token):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing or invalid CSRF token")
    return ctx
