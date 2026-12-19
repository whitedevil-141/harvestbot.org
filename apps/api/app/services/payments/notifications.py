"""Discord webhook notifications for payment events.

Sends are async. The original posted through a synchronous client from inside
async request handlers, blocking the event loop on every successful payment —
which, now that the same loop serves chat turns, would stall unrelated users.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

log = get_logger(__name__)

EMBED_COLOR = 0x23F8FF


class DiscordNotifier:
    def __init__(self, settings: Settings, http: httpx.AsyncClient):
        self._webhook_url = settings.discord_webhook_url
        self._http = http

    @property
    def configured(self) -> bool:
        return bool(self._webhook_url)

    async def send_embed(
        self,
        title: str,
        description: str,
        fields: list[dict],
        color: int = EMBED_COLOR,
    ) -> None:
        if not self.configured:
            return

        payload = {
            "username": "HarvestBot Payments",
            "embeds": [
                {
                    "title": title,
                    "description": description,
                    "color": color,
                    "fields": fields,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            ],
        }
        try:
            await self._http.post(self._webhook_url, json=payload)
        except Exception:  # noqa: BLE001
            # A notification failure must never fail the payment that triggered
            # it — the customer has already been charged.
            log.exception("discord webhook failed")

    async def key_delivered(
        self,
        *,
        key: str,
        amount: int,
        plan_days: int,
        coin: str,
        network: str,
        order_id: str | None = None,
        transaction_id: str | None = None,
        redeem_code: str | None = None,
        source: str | None = None,
        existing_username: str | None = None,
        message: str | None = None,
    ) -> None:
        fields: list[dict] = []
        _append(fields, "Order ID", order_id, True)
        _append(fields, "Transaction ID", transaction_id, False)
        _append(fields, "Redeem Code", redeem_code, False)
        _append(fields, "Amount", amount, True)
        _append(fields, "Plan Days", plan_days, True)
        _append(fields, "Coin", coin, True)
        _append(fields, "Network", network, True)

        if existing_username:
            _append(fields, "Existing Username", existing_username, False)
            _append(fields, "Message", message or "Successfully extended user(s)!", False)
        else:
            _append(fields, "License Key", f"```{key}```", False)

        if not fields:
            return

        title = "License Key Delivered"
        description = "A license key has been delivered."
        if source:
            description = f"A license key has been delivered via {source}."
        if existing_username:
            title = "License Extended"
            description = message or (
                f"An existing user was extended via {source or 'payment verification'}."
            )

        await self.send_embed(title=title, description=description, fields=fields)


def _append(fields: list[dict], name: str, value: Any, inline: bool = True) -> None:
    if value is None:
        return
    text = str(value).strip()
    if not text:
        return
    fields.append({"name": name, "value": text, "inline": inline})
