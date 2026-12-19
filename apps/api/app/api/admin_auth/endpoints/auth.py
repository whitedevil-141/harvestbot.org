"""Admin login/logout/session endpoints.

Mounted under /api/admin. Login mints a signed bearer token and returns it in
the body; the SPA stores it and sends it back as `Authorization: Bearer <token>`
on every admin request. The token is stateless and self-expiring, so logout is a
client-side discard and this endpoint has nothing to revoke. The same token is
accepted by the split-out chatbot, which shares ADMIN_SESSION_SECRET, so one
login spans both operator surfaces.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from app.core.admin_auth import (
    bearer_token,
    client_ip,
    issue_token,
    rate_limiter,
    read_session,
    require_admin,
    verify_password,
)
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.schemas.admin import LoginRequest, SessionInfo, TokenResponse

log = get_logger(__name__)

router = APIRouter(prefix="/auth", tags=["admin:auth"])


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    client = client_ip(request)

    if not rate_limiter.check(client):
        log.warning("admin login rate limited", extra={"extra": {"client": client}})
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
        )

    if not verify_password(payload.password, settings):
        rate_limiter.record_failure(client)
        log.warning("admin login failed", extra={"extra": {"client": client}})
        # Same message whether the password was wrong or auth is unconfigured:
        # the difference is only useful to an attacker.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid password"
        )

    rate_limiter.reset(client)
    log.info("admin login", extra={"extra": {"client": client}})
    return TokenResponse(token=issue_token(settings))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout() -> None:
    """No-op server-side: the bearer token is stateless, so there is nothing to
    revoke. Kept so the SPA's logout call has somewhere to land; the client
    discards its stored token regardless of the response."""
    return None


@router.get("/me", response_model=SessionInfo)
async def me(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> SessionInfo:
    """Session probe. Returns 200 either way so the SPA can route on the body
    rather than having to treat a 401 as a non-error."""
    session = read_session(bearer_token(authorization), settings)
    if session is None:
        return SessionInfo(authenticated=False)
    return SessionInfo(authenticated=True, issued_at=session.get("iat"))


@router.get("/check")
async def check(_: dict = Depends(require_admin)) -> dict[str, bool]:
    """401s when unauthenticated — used to verify the guard itself."""
    return {"ok": True}
