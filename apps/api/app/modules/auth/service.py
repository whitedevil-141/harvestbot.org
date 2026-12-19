"""Admin authentication: login, sessions, 2FA.

Sessions are opaque 256-bit random tokens. The cookie holds the token; the
database holds only its SHA-256 and a per-session CSRF token. That makes a
session revocable server-side (logout, logout-everywhere, password change),
which the old stateless signed token could not be.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta

import pyotp
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.base import aware, utcnow
from app.db.models import AdminSession, AdminUser, AuthAttempt
from app.modules.audit import service as audit
from app.modules.auth import passwords

#: Don't write last_seen on every request; once a minute is enough for a
#: 12-hour idle timeout.
_TOUCH_INTERVAL = timedelta(seconds=60)


class AuthError(Exception):
    """Base for auth failures the router maps to HTTP statuses."""


class InvalidCredentials(AuthError):
    pass


class TotpRequired(AuthError):
    pass


class Throttled(AuthError):
    def __init__(self, retry_after: int):
        super().__init__("too many attempts")
        self.retry_after = retry_after


@dataclass
class IssuedSession:
    token: str
    session: AdminSession
    user: AdminUser


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normalize_email(email: str) -> str:
    return email.strip().lower()


# ---- throttling -----------------------------------------------------------
async def _check_throttle(db: AsyncSession, settings: Settings, ip: str, email: str) -> None:
    now = utcnow()
    since = now - timedelta(seconds=settings.login_window_seconds)
    failed = AuthAttempt.succeeded.is_(False)

    for where, limit in (
        ((AuthAttempt.ip == ip, AuthAttempt.email == email), settings.login_max_failures_per_identity),
        ((AuthAttempt.ip == ip,), settings.login_max_failures_per_ip),
        # Independent of the source address, so rotating IPs (or forging a
        # header) cannot buy unlimited guesses against one account.
        ((AuthAttempt.email == email,), settings.login_max_failures_per_email),
    ):
        row = (
            await db.execute(
                select(func.count(), func.min(AuthAttempt.created_at)).where(
                    failed, AuthAttempt.created_at > since, *where
                )
            )
        ).one()
        count, oldest = row
        if count >= limit:
            oldest = aware(oldest) or now
            retry = int((oldest + timedelta(seconds=settings.login_window_seconds) - now).total_seconds()) + 1
            raise Throttled(max(retry, 1))


async def _record_attempt(db: AsyncSession, ip: str, email: str, ok: bool) -> None:
    db.add(AuthAttempt(ip=ip, email=email[:320], succeeded=ok))
    if ok:
        # A good login proves the owner is here, so it forgives earlier failures
        # against this account (typos, or someone else guessing).
        await db.execute(delete(AuthAttempt).where(AuthAttempt.email == email, AuthAttempt.succeeded.is_(False)))


# ---- login / sessions -----------------------------------------------------
async def login(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
    totp_code: str | None,
    ip: str,
    user_agent: str | None,
) -> IssuedSession:
    email = normalize_email(email)
    await _check_throttle(db, settings, ip, email)

    user = (await db.execute(select(AdminUser).where(AdminUser.email == email))).scalar_one_or_none()
    password_ok = passwords.verify_password(password, user.password_hash if user else None)

    if not (user and user.is_active and password_ok):
        await _record_attempt(db, ip, email, False)
        await db.commit()  # the failure must persist even though we raise
        raise InvalidCredentials()

    if user.totp_enabled:
        if not totp_code:
            raise TotpRequired()
        if not _totp_valid(user, totp_code):
            await _record_attempt(db, ip, email, False)
            await db.commit()
            raise InvalidCredentials()

    await _record_attempt(db, ip, email, True)

    if passwords.needs_rehash(user.password_hash):
        user.password_hash = passwords.hash_password(password)

    issued = await _create_session(db, settings, user, ip, user_agent)
    user.last_login_at = utcnow()
    audit.record(db, action="auth.login", actor_id=user.id, actor_email=user.email, ip=ip)
    await db.commit()
    return issued


async def _create_session(
    db: AsyncSession, settings: Settings, user: AdminUser, ip: str, user_agent: str | None
) -> IssuedSession:
    token = secrets.token_urlsafe(32)
    now = utcnow()
    session = AdminSession(
        user_id=user.id,
        token_hash=hash_token(token),
        csrf_token=secrets.token_urlsafe(32),
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(seconds=settings.session_absolute_seconds),
        ip=ip,
        user_agent=(user_agent or "")[:300] or None,
    )
    db.add(session)
    await db.flush()
    return IssuedSession(token=token, session=session, user=user)


async def resolve_session(
    db: AsyncSession, settings: Settings, token: str | None
) -> tuple[AdminSession, AdminUser] | None:
    """The live session for a cookie token, or None.

    Live means: not revoked, inside its absolute lifetime, touched within the
    idle window, and its user still active.
    """
    if not token:
        return None
    now = utcnow()
    row = (
        await db.execute(
            select(AdminSession, AdminUser)
            .join(AdminUser, AdminUser.id == AdminSession.user_id)
            .where(AdminSession.token_hash == hash_token(token))
        )
    ).first()
    if row is None:
        return None
    session, user = row

    if session.revoked_at is not None or not user.is_active:
        return None
    if aware(session.expires_at) <= now:
        return None
    if now - aware(session.last_seen_at) > timedelta(seconds=settings.session_idle_seconds):
        return None

    if now - aware(session.last_seen_at) > _TOUCH_INTERVAL:
        session.last_seen_at = now
        await db.commit()
    return session, user


async def revoke_session(db: AsyncSession, session_id: str, user_id: str) -> bool:
    result = await db.execute(
        update(AdminSession)
        .where(
            AdminSession.id == session_id,
            AdminSession.user_id == user_id,
            AdminSession.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
    )
    return result.rowcount > 0


async def revoke_all(db: AsyncSession, user_id: str, *, except_id: str | None = None) -> int:
    stmt = update(AdminSession).where(AdminSession.user_id == user_id, AdminSession.revoked_at.is_(None))
    if except_id:
        stmt = stmt.where(AdminSession.id != except_id)
    return (await db.execute(stmt.values(revoked_at=utcnow()))).rowcount


async def list_sessions(db: AsyncSession, user_id: str) -> list[AdminSession]:
    now = utcnow()
    rows = (
        await db.execute(
            select(AdminSession)
            .where(
                AdminSession.user_id == user_id,
                AdminSession.revoked_at.is_(None),
                AdminSession.expires_at > now,
            )
            .order_by(AdminSession.last_seen_at.desc())
        )
    ).scalars()
    return list(rows)


async def purge_expired(db: AsyncSession, settings: Settings) -> None:
    """Drop long-dead sessions and old login attempts."""
    cutoff = utcnow() - timedelta(days=30)
    await db.execute(delete(AdminSession).where(AdminSession.expires_at < cutoff))
    await db.execute(delete(AuthAttempt).where(AuthAttempt.created_at < cutoff))
    await db.commit()


# ---- passwords ------------------------------------------------------------
async def change_password(
    db: AsyncSession, user: AdminUser, *, current: str, new: str, keep_session_id: str, ip: str
) -> None:
    if not passwords.verify_password(current, user.password_hash):
        raise InvalidCredentials()
    passwords.validate_policy(new, email=user.email)
    user.password_hash = passwords.hash_password(new)
    # A password change ends every other login: that is the point of changing it.
    revoked = await revoke_all(db, user.id, except_id=keep_session_id)
    audit.record(
        db,
        action="auth.password_changed",
        actor_id=user.id,
        actor_email=user.email,
        after={"sessions_revoked": revoked},
        ip=ip,
    )
    await db.commit()


# ---- 2FA ------------------------------------------------------------------
def _totp_valid(user: AdminUser, code: str) -> bool:
    if not user.totp_secret:
        return False
    return pyotp.TOTP(user.totp_secret).verify(code.strip().replace(" ", ""), valid_window=1)


def totp_begin(user: AdminUser, issuer: str) -> tuple[str, str]:
    """Generate (but do not yet enforce) a TOTP secret."""
    user.totp_secret = pyotp.random_base32()
    user.totp_enabled = False
    uri = pyotp.TOTP(user.totp_secret).provisioning_uri(name=user.email, issuer_name=issuer)
    return user.totp_secret, uri


async def totp_enable(db: AsyncSession, user: AdminUser, code: str, ip: str) -> None:
    if user.totp_enabled or not user.totp_secret:
        raise AuthError("2FA setup has not been started")
    if not _totp_valid(user, code):
        raise InvalidCredentials()
    user.totp_enabled = True
    audit.record(db, action="auth.totp_enabled", actor_id=user.id, actor_email=user.email, ip=ip)
    await db.commit()


async def totp_disable(db: AsyncSession, user: AdminUser, password: str, code: str, ip: str) -> None:
    if not passwords.verify_password(password, user.password_hash) or not _totp_valid(user, code):
        raise InvalidCredentials()
    user.totp_enabled = False
    user.totp_secret = None
    audit.record(db, action="auth.totp_disabled", actor_id=user.id, actor_email=user.email, ip=ip)
    await db.commit()


# ---- accounts (CLI) -------------------------------------------------------
async def create_admin(db: AsyncSession, email: str, password: str) -> AdminUser:
    email = normalize_email(email)
    passwords.validate_policy(password, email=email)
    existing = (await db.execute(select(AdminUser).where(AdminUser.email == email))).scalar_one_or_none()
    if existing:
        raise AuthError(f"An admin with email {email} already exists")
    user = AdminUser(email=email, password_hash=passwords.hash_password(password))
    db.add(user)
    audit.record(db, action="admin.created", actor_email="cli", entity_type="admin", entity_id=email)
    await db.commit()
    return user
