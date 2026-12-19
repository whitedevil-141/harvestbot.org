"""KeyAuth seller API client.

KeyAuth authenticates with the seller key as a query parameter and returns
either JSON or bare text depending on the call, so both shapes are supported
here. Every method is blocking and must be reached through run_blocking().
"""
from __future__ import annotations

import urllib.parse
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

log = get_logger(__name__)


class KeyAuthNotConfigured(RuntimeError):
    pass


class KeyAuthRequestError(RuntimeError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class KeyAuthClient:
    def __init__(self, settings: Settings, http: httpx.Client):
        self._api_url = settings.keyauth_api_url
        self._seller_key = settings.keyauth_seller_key
        self._http = http

    @property
    def configured(self) -> bool:
        return bool(self._api_url and self._seller_key)

    def _url(self, params: dict[str, Any]) -> str:
        if not self.configured:
            raise KeyAuthNotConfigured("KeyAuth not configured")
        query = {"sellerkey": self._seller_key, **params}
        url = f"{self._api_url}?{urllib.parse.urlencode(query)}"
        log.debug("keyauth url: sellerkey=%s..., params=%s", self._seller_key[:8] if self._seller_key else "", params)
        return url

    def get_json(self, params: dict[str, Any]) -> dict[str, Any]:
        url = self._url(params)
        log.debug("keyauth GET: %s", url)
        resp = self._http.get(url)
        log.debug("keyauth response %s: %s", resp.status_code, resp.text[:1000])

        try:
            data: Any = resp.json()
        except ValueError:
            data = None

        if resp.status_code >= 400:
            if isinstance(data, dict):
                return data
            detail = (resp.text or "").strip() or f"HTTP {resp.status_code}"
            raise KeyAuthRequestError(resp.status_code, detail)

        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected KeyAuth response: {data!r}")
        return data

    def get_text(self, params: dict[str, Any]) -> str:
        url = self._url(params)
        log.debug("keyauth GET text: %s", url)
        resp = self._http.get(url)
        log.debug("keyauth response %s: %s", resp.status_code, resp.text[:500])
        resp.raise_for_status()
        return resp.text.strip()

    # ---- operations ------------------------------------------------------

    def generate_key(self, expiry_days: int) -> str:
        days_padded = f"{expiry_days:03d}"
        key = self.get_text(
            {
                "type": "add",
                "expiry": expiry_days,
                "mask": f"{days_padded}days-******-******-******-******-******",
                "owner": "website",
                "level": 1,
                "amount": 1,
                "format": "text",
                "character": 1,
            }
        )
        if not key or len(key) < 10:
            raise RuntimeError("Invalid keygen response")
        return key

    def verify_user(self, username: str) -> dict[str, Any]:
        return self.get_json({"type": "verifyuser", "user": username})

    def extend_user(self, username: str, expiry_days: int) -> dict[str, Any]:
        if not self.configured:
            raise KeyAuthNotConfigured("KeyAuth not configured")
        # Built by hand rather than via _url(): the endpoint expects a literal
        # `&&sub=default`, which urlencode would not reproduce.
        url = (
            f"{self._api_url}?sellerkey={self._seller_key}&type=extend"
            f"&user={urllib.parse.quote(username)}&&sub=default"
            f"&expiry={expiry_days}&activeOnly=0"
        )
        resp = self._http.get(url)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected KeyAuth response: {data!r}")
        return data

    def edit_var(self, varid: str, data: str) -> None:
        if not self.configured:
            raise KeyAuthNotConfigured("KeyAuth not configured")
        url = (
            f"{self._api_url}?sellerkey={self._seller_key}&type=editvar"
            f"&varid={varid}&data={urllib.parse.quote(data)}"
        )
        resp = self._http.get(url)
        resp.raise_for_status()
