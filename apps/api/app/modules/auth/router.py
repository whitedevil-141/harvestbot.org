"""Admin auth endpoints, mounted at /api/admin/auth."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.net import client_ip
from app.db.session import get_session
from app.integrations.notifications import spawn
from app.modules.auth import passwords, service
from app.modules.auth.deps import AdminContext, check_origin, optional_admin, require_admin
from app.modules.auth.schemas import (
    AdminOut,
    ChangePasswordIn,
    LoginIn,
    MeOut,
    SessionOut,
    TotpCodeIn,
    TotpDisableIn,
    TotpSetupOut,
)

log = get_logger(__name__)
router = APIRouter(prefix="/auth", tags=["admin:auth"])

# One lockout alert per account per window. Otherwise whoever is guessing passwords
# also floods the channel, and Discord rate-limits the webhook that matters most.
_LOCKOUT_ALERT_EVERY = 15 * 60


def _notify_security(request: Request, title: str, description: str, fields, *, alert=False):
    notifier = getattr(request.app.state, "notifier", None)
    if notifier is not None and notifier.configured:
        spawn(notifier.security_event(title, description, fields, alert=alert))


def _device(request: Request) -> str:
    return (request.headers.get("user-agent") or "unknown")[:120]


def _me(ctx: AdminContext) -> MeOut:
    return MeOut(
        authenticated=True,
        user=AdminOut(id=ctx.user.id, email=ctx.user.email, totp_enabled=ctx.user.totp_enabled),
        csrf_token=ctx.session.csrf_token,
        expires_at=ctx.session.expires_at,
    )


def _set_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_absolute_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        domain=settings.session_cookie_domain or None,
        path="/",
    )


def _clear_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        settings.session_cookie_name,
        domain=settings.session_cookie_domain or None,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


@router.post("/login", response_model=MeOut)
async def login(
    body: LoginIn,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> MeOut:
    check_origin(request, settings)
    ip = client_ip(request)
    try:
        issued = await service.login(
            db,
            settings,
            email=body.email,
            password=body.password,
            totp_code=body.totp_code,
            ip=ip,
            user_agent=request.headers.get("user-agent"),
        )
    except service.Throttled as exc:
        log.warning("admin login throttled", extra={"extra": {"ip": ip}})
        email_key = service.normalize_email(body.email)
        now = time.monotonic()
        # Per app instance, not module state: it must not leak between apps (or tests).
        alerted = getattr(request.app.state, "lockout_alerts", None)
        if alerted is None:
            alerted = request.app.state.lockout_alerts = {}
        if now - alerted.get(email_key, -1e9) > _LOCKOUT_ALERT_EVERY:
            alerted[email_key] = now
            _notify_security(
                request,
                "Admin Sign-in Locked",
                "Too many failed sign-in attempts. If this was not you, someone is guessing a password.",
                [
                    {"name": "Account", "value": email_key[:100], "inline": True},
                    {"name": "From", "value": ip, "inline": True},
                ],
                alert=True,
            )
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed attempts. Try again later.",
            headers={"Retry-After": str(exc.retry_after)},
        )
    except service.TotpRequired:
        # 401 with a machine-readable code so the UI can reveal the code field.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "totp_required")
    except service.InvalidCredentials:
        log.warning("admin login failed", extra={"extra": {"ip": ip}})
        # One message for unknown email, wrong password and wrong code.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")

    _set_cookie(response, settings, issued.token)
    ctx = AdminContext(user=issued.user, session=issued.session, ip=ip)
    _notify_security(
        request,
        "Admin Signed In",
        "A new dashboard session was started.",
        [
            {"name": "Account", "value": issued.user.email, "inline": True},
            {"name": "From", "value": ip, "inline": True},
            {"name": "Device", "value": _device(request), "inline": False},
        ],
    )
    return _me(ctx)


@router.get("/me", response_model=MeOut)
async def me(ctx: AdminContext | None = Depends(optional_admin)) -> MeOut:
    """Session probe. 200 either way so a signed-out boot is not an error."""
    if ctx is None:
        return MeOut(authenticated=False)
    return _me(ctx)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    ctx: AdminContext | None = Depends(optional_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> None:
    check_origin(request, settings)
    if ctx is not None:
        await service.revoke_session(db, ctx.session.id, ctx.user.id)
        await db.commit()
    _clear_cookie(response, settings)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    response: Response,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> None:
    await service.revoke_all(db, ctx.user.id)
    await db.commit()
    _clear_cookie(response, settings)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: ChangePasswordIn,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> None:
    try:
        await service.change_password(
            db,
            ctx.user,
            current=body.current_password,
            new=body.new_password,
            keep_session_id=ctx.session.id,
            ip=ctx.ip,
        )
    except service.InvalidCredentials:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    except passwords.WeakPassword as exc:
        raise HTTPException(422, str(exc))


@router.get("/sessions", response_model=list[SessionOut])
async def sessions(
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> list[SessionOut]:
    rows = await service.list_sessions(db, ctx.user.id)
    return [
        SessionOut(
            id=s.id,
            created_at=s.created_at,
            last_seen_at=s.last_seen_at,
            expires_at=s.expires_at,
            ip=s.ip,
            user_agent=s.user_agent,
            current=s.id == ctx.session.id,
        )
        for s in rows
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke(
    session_id: str,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> None:
    if not await service.revoke_session(db, session_id, ctx.user.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
    await db.commit()


@router.post("/totp/setup", response_model=TotpSetupOut)
async def totp_setup(
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> TotpSetupOut:
    if ctx.user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "2FA is already enabled")
    secret, uri = service.totp_begin(ctx.user, settings.totp_issuer)
    await db.commit()
    return TotpSetupOut(secret=secret, otpauth_uri=uri)


@router.post("/totp/enable", status_code=status.HTTP_204_NO_CONTENT)
async def totp_enable(
    body: TotpCodeIn,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> None:
    try:
        await service.totp_enable(db, ctx.user, body.code, ctx.ip)
    except service.InvalidCredentials:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That code is not valid")
    except service.AuthError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))


@router.post("/totp/disable", status_code=status.HTTP_204_NO_CONTENT)
async def totp_disable(
    body: TotpDisableIn,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> None:
    try:
        await service.totp_disable(db, ctx.user, body.password, body.code, ctx.ip)
    except service.InvalidCredentials:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Password or code is incorrect")
