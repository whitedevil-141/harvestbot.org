"""Discord webhook notifications for payment events.

Sends are async. The original posted through a synchronous client from inside
async request handlers, blocking the event loop on every successful payment —
which, now that the same loop serves chat turns, would stall unrelated users.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

log = get_logger(__name__)

EMBED_COLOR = 0x23F8FF
COLOR_GOOD = 0x2DD4BF
COLOR_WARN = 0xFBBF24
COLOR_BAD = 0xFF5555

# Discord rejects the whole message if any of these is exceeded, so a long note
# or an odd reference would otherwise silently lose the log entry.
_MAX_TITLE = 256
_MAX_DESCRIPTION = 4096
_MAX_FIELDS = 25
_MAX_FIELD_NAME = 256
_MAX_FIELD_VALUE = 1024


_pending: set[asyncio.Task] = set()


async def _safely(awaitable) -> None:
    try:
        await awaitable
    except Exception:  # noqa: BLE001
        log.exception("discord notification failed")


def spawn(awaitable) -> None:
    """Send a notification without making the caller wait for Discord.

    Not FastAPI's BackgroundTasks: those are dropped when the handler raises, and
    one of the events worth logging (a locked-out sign-in) is sent from exactly
    such a path. Exceptions are contained here so they cannot surface anywhere.
    """
    task = asyncio.get_running_loop().create_task(_safely(awaitable))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def drain() -> None:
    """Let in-flight notifications finish at shutdown, but never hang it."""
    if _pending:
        await asyncio.wait(set(_pending), timeout=3.0)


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
    ) -> bool:
        """Post one embed. Returns whether Discord accepted it; never raises.

        A notification failure must never fail the payment or admin action that
        triggered it, but it must not be invisible either: rejections (a deleted
        webhook, a 400 from an oversized field) are logged with Discord's reason.
        """
        if not self.configured:
            return False

        payload = {
            "username": "HarvestBot Payments",
            # Notes, usernames and redeem codes are free text. Without this an
            # "@everyone" in any of them would ping the whole server.
            "allowed_mentions": {"parse": []},
            "embeds": [
                {
                    "title": _clip(title, _MAX_TITLE),
                    "description": _clip(description, _MAX_DESCRIPTION),
                    "color": color,
                    "fields": [
                        {
                            "name": _clip(f["name"], _MAX_FIELD_NAME),
                            "value": _clip(f["value"], _MAX_FIELD_VALUE),
                            "inline": bool(f.get("inline", False)),
                        }
                        for f in fields[:_MAX_FIELDS]
                    ],
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            ],
        }

        for attempt in (1, 2):
            try:
                response = await self._http.post(self._webhook_url, json=payload)
            except Exception:  # noqa: BLE001
                log.exception("discord webhook failed")
                return False
            if response.status_code < 300:
                return True
            if response.status_code == 429 and attempt == 1:
                await asyncio.sleep(_retry_after(response))
                continue
            # Never log the URL: it is a credential.
            log.error(
                "discord webhook rejected the message",
                extra={"extra": {"status": response.status_code, "body": response.text[:300]}},
            )
            return False
        return False

    # -- admin activity ----------------------------------------------------
    # These carry no license keys: the audit trail belongs in a channel that
    # more people may read than the one purchases are delivered to.

    async def transaction_event(
        self,
        kind: str,
        *,
        reference: str,
        amount: Any,
        coin: str,
        network: str | None,
        plan: str | None,
        actor: str,
        reason: str | None = None,
        note: str | None = None,
    ) -> bool:
        titles = {
            "added": ("Transaction Added Manually", EMBED_COLOR, "An admin recorded a payment by hand."),
            "removed": (
                "Transaction Removed",
                COLOR_BAD,
                "An admin removed a transaction. Its reference stays reserved.",
            ),
            "restored": ("Transaction Restored", COLOR_GOOD, "An admin restored a removed transaction."),
        }
        title, color, description = titles[kind]
        fields: list[dict] = []
        _append(fields, "Reference", f"`{reference}`", False)
        _append(fields, "Amount", f"{_money(amount)} {coin}", True)
        _append(fields, "Plan", plan, True)
        _append(fields, "Method", network, True)
        _append(fields, "By", actor, True)
        _append(fields, "Reason", reason, False)
        _append(fields, "Note", note, False)
        return await self.send_embed(title=title, description=description, fields=fields, color=color)

    async def security_event(self, title: str, description: str, fields: list[dict], *, alert: bool = False) -> bool:
        return await self.send_embed(
            title=title, description=description, fields=fields, color=COLOR_WARN if alert else EMBED_COLOR
        )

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
            description = message or (f"An existing user was extended via {source or 'payment verification'}.")

        await self.send_embed(title=title, description=description, fields=fields)


def _clip(value: Any, limit: int) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _money(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"${number:,.2f}".replace(".00", "")


def _retry_after(response: httpx.Response) -> float:
    """Discord says how long to wait; cap it so a request is never held for long."""
    try:
        wait = float(response.json().get("retry_after", 1))
    except Exception:  # noqa: BLE001
        wait = 1.0
    return min(max(wait, 0.1), 5.0)


def _append(fields: list[dict], name: str, value: Any, inline: bool = True) -> None:
    if value is None:
        return
    text = str(value).strip()
    if not text:
        return
    fields.append({"name": name, "value": text, "inline": inline})
