"""Request/response models for the admin auth endpoints."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)
    # Required only when the account has 2FA enabled.
    totp_code: str | None = Field(default=None, max_length=12)


class AdminOut(BaseModel):
    id: str
    email: str
    totp_enabled: bool


class MeOut(BaseModel):
    authenticated: bool
    user: AdminOut | None = None
    # The synchronizer token: send it back as X-CSRF-Token on every
    # state-changing request. Only ever returned to an authenticated caller.
    csrf_token: str | None = None
    expires_at: datetime | None = None


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class SessionOut(BaseModel):
    id: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    ip: str | None
    user_agent: str | None
    current: bool


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class TotpCodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class TotpDisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    code: str = Field(min_length=6, max_length=12)
