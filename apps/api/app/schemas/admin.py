"""Request/response models for the operator admin auth endpoints."""
from __future__ import annotations

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=500)


class SessionInfo(BaseModel):
    authenticated: bool
    issued_at: int | None = None


class TokenResponse(BaseModel):
    """Login response: the signed bearer token the SPA stores and replays."""

    token: str
