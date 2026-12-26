"""The Discord server, over the bot's REST API: invites, roles and members.

Reseller tracking rests on one Discord feature: an invite can carry `role_ids`,
and Discord itself grants those roles to whoever joins through it. Each reseller
has their own role and invite, so the role a new member holds says who brought them
in. It is noted down and removed within a minute (attribution.sync_members), and if
we are offline it simply waits. Discord has no supported way for a bot to ask later
which invite someone used. The usual alternative, comparing invite use
counts on every join event, needs a bot that never misses an event and guesses
wrong when two people join at once.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

log = get_logger(__name__)

_PAGE = 1000


class DiscordError(Exception):
    """Discord refused or could not be reached. The message is safe to show an admin."""


class DiscordGuild:
    def __init__(self, settings: Settings, http: httpx.AsyncClient):
        self._http = http
        self._base = settings.discord_api_base
        self._guild_id = settings.discord_guild_id
        self._channel_id = settings.discord_invite_channel_id
        self._headers = {"Authorization": f"Bot {settings.discord_bot_token}"}

    async def _call(self, method: str, path: str, **kwargs) -> httpx.Response:
        for attempt in (1, 2):
            try:
                response = await self._http.request(method, f"{self._base}{path}", headers=self._headers, **kwargs)
            except httpx.HTTPError as exc:
                raise DiscordError("Could not reach Discord.") from exc
            if response.status_code == 429 and attempt == 1:
                await asyncio.sleep(_retry_after(response))
                continue
            break
        return response

    async def _json(self, method: str, path: str, *, doing: str, **kwargs):
        response = await self._call(method, path, **kwargs)
        if response.status_code >= 300:
            raise DiscordError(_explain(response, doing))
        return response.json()

    async def ensure_role(self, role_id: str | None, name: str) -> str:
        """`role_id` if that role still exists in the server, else a new one."""
        if role_id:
            roles = await self._json("GET", f"/guilds/{self._guild_id}/roles", doing="read the server's roles")
            if any(r["id"] == role_id for r in roles):
                return role_id
        role = await self._json(
            "POST",
            f"/guilds/{self._guild_id}/roles",
            doing="create the tracking role",
            # No permissions at all: the role is a label, never a grant.
            json={"name": name[:100], "permissions": "0", "hoist": False, "mentionable": False},
        )
        return role["id"]

    async def create_invite(self, role_id: str) -> str:
        """An invite that never expires, for any number of people, that grants `role_id`. Returns its code."""
        channel = self._channel_id or await self._default_channel()
        invite = await self._json(
            "POST",
            f"/channels/{channel}/invites",
            doing="create the invite",
            json={"max_age": 0, "max_uses": 0, "unique": True, "role_ids": [role_id]},
        )
        # Discord lists the roles an invite grants. Without ours it would bring in
        # members nobody could trace, so say so instead of handing it out.
        if all(r.get("id") != role_id for r in invite.get("roles") or []):
            raise DiscordError("Discord made an invite that does not give the tracking role, so it was not used.")
        if invite.get("max_age") or invite.get("max_uses") or invite.get("expires_at"):
            raise DiscordError("Discord made an invite that expires, so it was not used.")
        return invite["code"]

    async def _default_channel(self) -> str:
        guild = await self._json("GET", f"/guilds/{self._guild_id}", doing="read the server")
        channel = guild.get("system_channel_id") or guild.get("rules_channel_id")
        if not channel:
            raise DiscordError("Set DISCORD_INVITE_CHANNEL_ID: the server has no system or rules channel.")
        return channel

    async def member_role_ids(self, discord_id: str) -> set[str]:
        """The member's roles; empty when they are not in the server."""
        response = await self._call("GET", f"/guilds/{self._guild_id}/members/{discord_id}")
        if response.status_code == 404:
            return set()
        if response.status_code >= 300:
            raise DiscordError(_explain(response, "read the member"))
        return set(response.json().get("roles") or [])

    async def remove_role(self, discord_id: str, role_id: str) -> None:
        response = await self._call("DELETE", f"/guilds/{self._guild_id}/members/{discord_id}/roles/{role_id}")
        # 404: they left, or the role was deleted. Either way it is gone.
        if response.status_code >= 300 and response.status_code != 404:
            raise DiscordError(_explain(response, "take the tracking role off a member"))

    async def members(self) -> AsyncIterator[dict]:
        """Every human in the server."""
        after = "0"
        while True:
            page = await self._json(
                "GET",
                f"/guilds/{self._guild_id}/members",
                doing="list members (is the Server Members intent on?)",
                params={"limit": _PAGE, "after": after},
            )
            for member in page:
                if not member["user"].get("bot"):
                    yield member
            if len(page) < _PAGE:
                return
            after = max((m["user"]["id"] for m in page), key=int)


def _retry_after(response: httpx.Response) -> float:
    try:
        wait = float(response.json().get("retry_after", 1))
    except Exception:  # noqa: BLE001
        wait = 1.0
    return min(max(wait, 0.1), 5.0)


def _explain(response: httpx.Response, doing: str) -> str:
    try:
        reason = str(response.json().get("message") or "")
    except Exception:  # noqa: BLE001
        reason = ""
    log.error(
        "discord refused",
        extra={"extra": {"doing": doing, "status": response.status_code, "body": response.text[:300]}},
    )
    if response.status_code == 403:
        return f"Discord would not let the bot {doing}. It needs the Create Invite and Manage Roles permissions."
    return f"Discord could not {doing} (HTTP {response.status_code}{': ' + reason if reason else ''})."
