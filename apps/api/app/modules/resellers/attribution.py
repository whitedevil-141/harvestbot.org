"""Who brought a customer in, and crediting them when that customer pays.

A customer is recognised by, in order:

1. an existing referral record: the first reseller recorded keeps the customer;
2. the role their Discord invite gave them (see integrations/discord_guild.py).
   It is only a carrier: sync_members turns it into a record within a minute and
   takes it off them again;
3. the ?ref= code the website carried through checkout.

Two rules keep it honest. Someone who had already paid before any reseller was
recorded is nobody's referral, and a reseller's own purchases earn nothing. And a
?ref= code is written down only once the Discord identity is proven by OAuth or a
real payment has gone through: otherwise anyone could claim the whole member list
by posting other people's ids.

Everything called from checkout or login swallows its own errors. A buyer must
never lose a license, or be unable to sign in, over someone else's commission.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.db.models import (
    REFERRAL_DISCORD,
    REFERRAL_WEBSITE,
    RESELLER_ACTIVE,
    DiscordUser,
    Reseller,
    ResellerCommission,
    ResellerReferral,
    VerifiedPayment,
)
from app.integrations.discord_guild import DiscordError, DiscordGuild
from app.modules.payments.plans import plan_id
from app.modules.resellers.program import commission_on, read_program

log = get_logger(__name__)

SessionFactory = async_sessionmaker[AsyncSession]

#: Discord is asked while a buyer waits, so it gets little time to answer.
ROLE_LOOKUP_TIMEOUT = 3.0

_SNOWFLAKE = re.compile(r"[0-9]{15,21}")
_CHUNK = 500


def clean_discord_id(value: object) -> str | None:
    text = str(value or "").strip()
    return text if _SNOWFLAKE.fullmatch(text) else None


def has_code(reseller: Reseller, code: str | None) -> bool:
    """Whether this is the reseller's code, now or before their invite was replaced."""
    wanted = (code or "").strip().lower()
    return wanted in {c.lower() for c in (reseller.code, *(reseller.old_codes or []))}


@dataclass(frozen=True)
class Referrer:
    """A buyer and the reseller to credit. `source` is None when the referral is
    already on record, else how it was just worked out."""

    discord_id: str
    reseller_id: str
    source: str | None


async def _owner(db: AsyncSession, discord_id: str) -> Reseller | None:
    known = await db.get(ResellerReferral, discord_id)
    return await db.get(Reseller, known.reseller_id) if known is not None else None


def _recorded(owner: Reseller, discord_id: str) -> Referrer | None:
    if owner.status != RESELLER_ACTIVE or owner.discord_id == discord_id:
        return None
    return Referrer(discord_id, owner.id, None)


async def _resolve(sm: SessionFactory, guild: DiscordGuild | None, discord_id: str, ref: str | None) -> Referrer | None:
    async with sm() as db:
        owner = await _owner(db, discord_id)
        if owner is not None:
            return _recorded(owner, discord_id)

        user = await db.get(DiscordUser, discord_id)
        if user is not None and user.paid:
            return None
        resellers = (
            (await db.execute(select(Reseller).where(Reseller.status == RESELLER_ACTIVE).order_by(Reseller.created_at)))
            .scalars()
            .all()
        )
    # The session is closed here: no connection is held while Discord answers.

    by_role = {r.discord_role_id: r for r in resellers if r.discord_role_id}
    if guild is not None and by_role:
        try:
            held = await asyncio.wait_for(guild.member_role_ids(discord_id), ROLE_LOOKUP_TIMEOUT)
        except (DiscordError, TimeoutError):
            log.warning("could not read member roles; falling back to the website referral")
            held = set()
        for role, reseller in by_role.items():
            if role in held:
                return (
                    None if reseller.discord_id == discord_id else Referrer(discord_id, reseller.id, REFERRAL_DISCORD)
                )
        # No role can also mean the sync took it off a moment ago. It always
        # writes the record first, so by now the record is there to be read.
        async with sm() as db:
            owner = await _owner(db, discord_id)
        if owner is not None:
            return _recorded(owner, discord_id)

    for reseller in resellers:
        if has_code(reseller, ref) and reseller.discord_id != discord_id:
            return Referrer(discord_id, reseller.id, REFERRAL_WEBSITE)
    return None


async def _record_referral(db: AsyncSession, referrer: Referrer, username: str | None = None) -> bool:
    """Write the referral down. False if someone else recorded one first."""
    try:
        async with db.begin_nested():
            db.add(
                ResellerReferral(
                    discord_id=referrer.discord_id,
                    reseller_id=referrer.reseller_id,
                    source=referrer.source,
                    username=(username or "")[:100] or None,
                )
            )
        return True
    except IntegrityError:
        return False


async def find_referrer(payments, discord_id: str | None, ref: str | None) -> Referrer | None:
    """Who to credit if this buyer's payment goes through. Records nothing.

    Must run before the payment completes: afterwards the buyer counts as an
    existing customer. Never raises.
    """
    buyer = clean_discord_id(discord_id)
    if buyer is None:
        return None
    try:
        return await _resolve(payments.sessionmaker, getattr(payments, "guild", None), buyer, ref)
    except Exception:  # noqa: BLE001
        log.exception("referral lookup failed")
        return None


async def record_login(payments, discord_id: str, username: str | None, ref: str | None) -> None:
    """A visitor proved their Discord identity through OAuth. Never raises."""
    try:
        referrer = await _resolve(payments.sessionmaker, getattr(payments, "guild", None), discord_id, ref)
        if referrer is not None and referrer.source is not None:
            async with payments.sessionmaker() as db:
                await _record_referral(db, referrer, username)
                await db.commit()
    except Exception:  # noqa: BLE001
        log.exception("could not record referral at login")


async def credit_sale(db: AsyncSession, reseller: Reseller, payment: VerifiedPayment, discord_id: str | None) -> bool:
    """Add the commission for one payment at today's rate. The caller commits.

    False if the payment is already credited to someone (the unique payment_id
    decides). Raises ValueError if its amount is not a plan price.
    """
    plan = plan_id(payment.amount)
    if plan is None:
        raise ValueError("The amount does not match any plan")
    sale = Decimal(payment.amount)
    rate = (await read_program(db)).rate_for(reseller, plan)
    try:
        async with db.begin_nested():
            db.add(
                ResellerCommission(
                    reseller_id=reseller.id,
                    payment_id=payment.id,
                    discord_id=discord_id,
                    plan_id=plan,
                    sale_amount=sale,
                    rate_pct=rate,
                    amount=commission_on(sale, rate),
                )
            )
        return True
    except IntegrityError:
        return False


async def record_sale(payments, referrer: Referrer | None, reference_id: str) -> None:
    """Credit a completed purchase. Never raises; a failure is announced so the
    sale can be credited by hand from the dashboard."""
    if referrer is None:
        return
    try:
        async with payments.sessionmaker() as db:
            reseller_id = referrer.reseller_id
            if referrer.source is not None and not await _record_referral(db, referrer):
                # Lost a race with the member sync or a login: the record wins.
                reseller_id = (await db.get(ResellerReferral, referrer.discord_id)).reseller_id
            payment = await db.scalar(select(VerifiedPayment).where(VerifiedPayment.reference_id == reference_id))
            await credit_sale(db, await db.get(Reseller, reseller_id), payment, referrer.discord_id)
            await db.commit()
    except Exception:  # noqa: BLE001
        log.exception("reseller commission not recorded", extra={"extra": {"reference": reference_id}})
        try:
            await payments.notifier.send_embed(
                title="Reseller Sale Not Credited",
                description="A referred customer bought a license but the commission could not be saved. "
                "Open the reseller in the dashboard and credit this transaction by hand.",
                fields=[{"name": "Reference", "value": f"`{reference_id}`", "inline": False}],
                color=0xFF5555,
            )
        except Exception:  # noqa: BLE001
            log.exception("uncredited sale alert failed")


# --- members who joined but have not bought yet ------------------------------


async def sync_members(sm: SessionFactory, guild: DiscordGuild) -> int:
    """Record who invited each new member, then take the tracking role off them.
    Returns how many are new.

    The role comes off only once the record is saved, so a failure at any point
    leaves the role in place for the next run (and for checkout, which reads it
    too). Members of a paused reseller are recorded as well: they earn nothing
    until it is resumed. Raises DiscordError if Discord refuses.
    """
    async with sm() as db:
        resellers = (
            (
                await db.execute(
                    select(Reseller).where(Reseller.discord_role_id.is_not(None)).order_by(Reseller.created_at)
                )
            )
            .scalars()
            .all()
        )
    if not resellers:
        return 0

    ours = {r.discord_role_id for r in resellers}
    carrying: list[tuple[str, str]] = []
    found: dict[str, tuple[Referrer, str | None]] = {}
    async for member in guild.members():
        held = set(member.get("roles") or [])
        discord_id = member["user"]["id"]
        carrying += [(discord_id, role) for role in held & ours]
        reseller = next((r for r in resellers if r.discord_role_id in held), None)
        if reseller is not None and reseller.discord_id != discord_id:
            referrer = Referrer(discord_id, reseller.id, REFERRAL_DISCORD)
            found[discord_id] = (referrer, member["user"].get("username"))

    added = 0
    ids = list(found)
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start : start + _CHUNK]
        async with sm() as db:
            skip = set(
                await db.scalars(select(ResellerReferral.discord_id).where(ResellerReferral.discord_id.in_(chunk)))
            ) | set(
                await db.scalars(
                    select(DiscordUser.discord_id).where(DiscordUser.discord_id.in_(chunk), DiscordUser.paid)
                )
            )
            for discord_id in chunk:
                if discord_id not in skip:
                    added += await _record_referral(db, *found[discord_id])
            await db.commit()

    if added:
        log.info("reseller joins recorded", extra={"extra": {"added": added}})
    for discord_id, role in carrying:
        await guild.remove_role(discord_id, role)
    return added


async def sync_forever(sm: SessionFactory, guild: DiscordGuild, every_seconds: int) -> None:
    while True:
        await asyncio.sleep(every_seconds)
        try:
            await sync_members(sm, guild)
        except Exception:  # noqa: BLE001
            log.exception("reseller member sync failed")
