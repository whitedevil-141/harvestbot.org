"""Password hashing (argon2id) and policy."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()  # argon2id with the library's current defaults

MIN_LENGTH = 12
MAX_LENGTH = 128

# Verified against when the account does not exist, so a missing user costs the
# same as a wrong password and response time does not reveal which emails exist.
_DUMMY_HASH = _hasher.hash("hb-dummy-password-for-timing")


class WeakPassword(ValueError):
    pass


def validate_policy(password: str, *, email: str = "") -> None:
    if len(password) < MIN_LENGTH:
        raise WeakPassword(f"Password must be at least {MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        raise WeakPassword(f"Password must be at most {MAX_LENGTH} characters.")
    if email and password.lower() == email.lower():
        raise WeakPassword("Password must not be your email address.")
    if len(set(password)) < 5:
        raise WeakPassword("Password is too repetitive.")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Constant-effort check; a None hash is verified against a dummy."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)
