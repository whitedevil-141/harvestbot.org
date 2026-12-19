"""Admin dashboard authentication.

Scope: one operator, one password. There is no user table because there are no
users — adding one would be ceremony without a beneficiary.

Deliberate choices:
  - **bcrypt directly, not passlib.** passlib is unmaintained and its bcrypt
    backend raises against bcrypt >= 4.1.
  - **A signed bearer token, not a JWT.** The payload is `{"sub": "admin"}`;
    there are no claims, no audience, no third party to verify it. itsdangerous
    gives exactly signature + expiry. Login returns the token in the response
    body; the dashboard replays it as `Authorization: Bearer <token>`. It used
    to ride in an HttpOnly cookie, but the two operator surfaces now sit on
    different registrable domains (gateway on harvestbot.org, chatbot on
    Railway) that no single cookie can span — a bearer token attached by JS
    reaches either host, and any backend sharing ADMIN_SESSION_SECRET verifies
    it.
  - **Fail closed.** With neither password variable set, every login is
    rejected. A default password on an admin panel is worse than no panel.

This guards the operator surface only. The X-App-Secret scheme in
core/security.py protects the legacy admin endpoints; the two never overlap.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field

import bcrypt
from fastapi import Depends, Header, HTTPException, Request, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger(__name__)

#: Signing salt for the session token. Identical across the gateway and the
#: chatbot so a token minted by one verifies on the other (given a shared
#: ADMIN_SESSION_SECRET); never change it on one side alone.
_SALT = "ai-support-admin-session"

#: Brute-force budget per client IP.
_MAX_ATTEMPTS = 5
_WINDOW_SECONDS = 15 * 60

#: Generated once per process when no secret is configured. Sessions then die
#: on restart, which is inconvenient but never insecure — on a single process.
#: Across several it is neither: two processes hold two different secrets, so
#: whether a token verifies depends on which one answered the request. See
#: _warn_ephemeral_rejection below.
_EPHEMERAL_SECRET = secrets.token_urlsafe(32)


def _serializer(settings: Settings) -> URLSafeTimedSerializer:
    secret = settings.admin_session_secret or _EPHEMERAL_SECRET
    return URLSafeTimedSerializer(secret, salt=_SALT)


def session_secret_source(settings: Settings) -> str:
    """'env' when ADMIN_SESSION_SECRET is set, 'ephemeral' otherwise."""
    return "env" if settings.admin_session_secret else "ephemeral"


# ---- password ------------------------------------------------------------
def verify_password(password: str, settings: Settings) -> bool:
    """Check a submitted password against the configured hash or plaintext."""
    if settings.admin_password_hash:
        try:
            return bcrypt.checkpw(
                password.encode("utf-8"), settings.admin_password_hash.encode("utf-8")
            )
        except (ValueError, TypeError) as exc:
            log.error("ADMIN_PASSWORD_HASH is not a valid bcrypt hash",
                      extra={"extra": {"error": str(exc)}})
            return False

    if settings.admin_password:
        # compare_digest keeps the comparison constant-time.
        return secrets.compare_digest(password, settings.admin_password)

    log.error("admin login attempted but neither ADMIN_PASSWORD nor "
              "ADMIN_PASSWORD_HASH is set; refusing all logins")
    return False


def hash_password(password: str) -> str:
    """Helper for generating a value for ADMIN_PASSWORD_HASH."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


# ---- rate limiting -------------------------------------------------------
@dataclass
class _Bucket:
    count: int = 0
    window_start: float = field(default_factory=time.monotonic)


class LoginRateLimiter:
    """Per-IP fixed window. In-process on purpose — no Redis dependency."""

    def __init__(self, max_attempts: int = _MAX_ATTEMPTS, window: int = _WINDOW_SECONDS) -> None:
        self._max = max_attempts
        self._window = window
        self._buckets: dict[str, _Bucket] = {}

    def check(self, client: str) -> bool:
        """True if another attempt is allowed."""
        bucket = self._buckets.get(client)
        now = time.monotonic()
        if bucket is None or now - bucket.window_start > self._window:
            self._buckets[client] = _Bucket(window_start=now)
            return True
        return bucket.count < self._max

    def record_failure(self, client: str) -> None:
        bucket = self._buckets.setdefault(client, _Bucket())
        bucket.count += 1

    def reset(self, client: str) -> None:
        self._buckets.pop(client, None)


rate_limiter = LoginRateLimiter()


# ---- token ---------------------------------------------------------------
#: One line per process, not one per rejected request: the dashboard fans out
#: five calls at a time, and five identical ERRORs per page load would bury the
#: signal in the thing it is trying to explain.
_warned_ephemeral = False


def _warn_ephemeral_rejection() -> None:
    """Explain a bad signature that ADMIN_SESSION_SECRET being unset accounts for.

    Deliberately not gated on `environment`: the deployment this was written for
    had ENVIRONMENT unset too, so the startup guard in app/main.py never fired.
    This one is reachable no matter how the environment is labelled.
    """
    global _warned_ephemeral
    if _warned_ephemeral:
        return
    _warned_ephemeral = True
    log.error(
        "rejected an admin session token while ADMIN_SESSION_SECRET is unset: "
        "each process signs with its own random key, so a multi-instance "
        "deployment rejects logins at random. Set ADMIN_SESSION_SECRET and redeploy."
    )


def issue_token(settings: Settings) -> str:
    """Mint the signed session token handed back at login.

    The same signed, URL-safe, self-expiring string the `admin_session` cookie
    used to carry — now returned in the login response body and replayed as an
    `Authorization: Bearer` header instead. read_session checks its expiry, and
    any backend that shares ADMIN_SESSION_SECRET verifies it, which is what lets
    one login span both operator surfaces on their separate domains. Readable
    from JS is the cost of crossing domains, so keep ADMIN_SESSION_TTL_SECONDS
    short.
    """
    return _serializer(settings).dumps({"sub": "admin", "iat": int(time.time())})


def read_session(token: str | None, settings: Settings) -> dict | None:
    if not token:
        return None
    try:
        return _serializer(settings).loads(
            token, max_age=settings.admin_session_ttl_seconds
        )
    except SignatureExpired:
        return None
    except BadSignature:
        # Also fires when ADMIN_SESSION_SECRET changed or the process restarted
        # without one — indistinguishable from tampering, and treated the same.
        # Treated the same, but not reported the same: with no secret set this
        # is overwhelmingly the ephemeral-key bug rather than an attacker, and
        # saying so is the difference between a glance at the logs and a long
        # hunt through per-endpoint auth that is working fine.
        if not settings.admin_session_secret:
            _warn_ephemeral_rejection()
        return None


# ---- dependency ----------------------------------------------------------
def bearer_token(authorization: str | None) -> str | None:
    """Pull the token out of an `Authorization: Bearer <token>` header.

    Returns None for a missing header, a non-Bearer scheme, or an empty token —
    all of which read_session then treats as "not authenticated".
    """
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


async def require_admin(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> dict:
    session = read_session(bearer_token(authorization), settings)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    return session


def client_ip(request: Request) -> str:
    # X-Forwarded-For is spoofable, but this only buckets rate limits; the
    # worst case is an attacker rate-limiting themselves less effectively.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
