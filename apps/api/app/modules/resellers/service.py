"""Managing resellers, their balances and payouts.

Balance = commissions on payments that are still completed, minus everything paid
out or reserved by an open request. It is always computed, never stored, so there
is no running total to drift: removing a transaction lowers it (below zero if that
commission was already paid out) and restoring it brings it back.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.db.models import (
    PAYOUT_PAID,
    PAYOUT_REJECTED,
    PAYOUT_REQUESTED,
    REFERRAL_DISCORD,
    REFERRAL_MANUAL,
    STATUS_COMPLETED,
    DiscordUser,
    Reseller,
    ResellerClicks,
    ResellerCommission,
    ResellerPayout,
    ResellerReferral,
    VerifiedPayment,
)
from app.integrations.discord_guild import DiscordError, DiscordGuild
from app.modules.audit import service as audit
from app.modules.auth.deps import AdminContext
from app.modules.resellers.attribution import credit_sale
from app.modules.resellers.program import CENT, Program, read_program, write_program
from app.modules.resellers.schemas import ProgramIn, ResellerIn, ResellerPatch
from app.modules.resellers.wallets import METHOD_LABELS, valid_address

RECENT = 100


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class Invalid(Exception):
    pass


def _audit(db: AsyncSession, ctx: AdminContext, action: str, entity_id, **kwargs) -> None:
    audit.record(
        db,
        action=action,
        actor_id=ctx.user.id,
        actor_email=ctx.user.email,
        entity_type="reseller",
        entity_id=entity_id,
        ip=ctx.ip,
        **kwargs,
    )


# --- balances ---------------------------------------------------------------


@dataclass
class Stats:
    clicks_website: int = 0
    visitors_website: int = 0
    clicks_discord: int = 0
    visitors_discord: int = 0
    referrals: int = 0
    referrals_discord: int = 0
    sales: int = 0
    sales_amount: Decimal = Decimal(0)
    earned: Decimal = Decimal(0)
    paid_out: Decimal = Decimal(0)
    requested: Decimal = Decimal(0)

    @property
    def balance(self) -> Decimal:
        return self.earned - self.paid_out - self.requested


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(CENT)


async def stats_for(db: AsyncSession, reseller_ids: list[str]) -> dict[str, Stats]:
    out = {rid: Stats() for rid in reseller_ids}

    clicks = await db.execute(
        select(
            ResellerClicks.reseller_id,
            ResellerClicks.link,
            func.sum(ResellerClicks.clicks),
            func.sum(ResellerClicks.visitors),
        )
        .where(ResellerClicks.reseller_id.in_(reseller_ids))
        .group_by(ResellerClicks.reseller_id, ResellerClicks.link)
    )
    for rid, link, total, visitors in clicks:
        setattr(out[rid], f"clicks_{link}", int(total))
        setattr(out[rid], f"visitors_{link}", int(visitors))

    referrals = await db.execute(
        select(
            ResellerReferral.reseller_id,
            func.count(),
            func.sum(case((ResellerReferral.source == REFERRAL_DISCORD, 1), else_=0)),
        )
        .where(ResellerReferral.reseller_id.in_(reseller_ids))
        .group_by(ResellerReferral.reseller_id)
    )
    for rid, total, via_discord in referrals:
        out[rid].referrals, out[rid].referrals_discord = total, int(via_discord or 0)

    sales = await db.execute(
        select(
            ResellerCommission.reseller_id,
            func.count(),
            func.sum(ResellerCommission.sale_amount),
            func.sum(ResellerCommission.amount),
        )
        .join(VerifiedPayment, VerifiedPayment.id == ResellerCommission.payment_id)
        .where(ResellerCommission.reseller_id.in_(reseller_ids), VerifiedPayment.status == STATUS_COMPLETED)
        .group_by(ResellerCommission.reseller_id)
    )
    for rid, count, sold, earned in sales:
        out[rid].sales, out[rid].sales_amount, out[rid].earned = count, _money(sold), _money(earned)

    payouts = await db.execute(
        select(ResellerPayout.reseller_id, ResellerPayout.status, func.sum(ResellerPayout.amount))
        .where(ResellerPayout.reseller_id.in_(reseller_ids))
        .group_by(ResellerPayout.reseller_id, ResellerPayout.status)
    )
    for rid, status, total in payouts:
        if status == PAYOUT_PAID:
            out[rid].paid_out = _money(total)
        elif status == PAYOUT_REQUESTED:
            out[rid].requested = _money(total)
    return out


async def stats_of(db: AsyncSession, reseller: Reseller) -> Stats:
    return (await stats_for(db, [reseller.id]))[reseller.id]


# --- reading ----------------------------------------------------------------


async def get(db: AsyncSession, reseller_id: str, *, lock: bool = False) -> Reseller:
    """`lock` serialises balance changes for one reseller (a no-op on SQLite)."""
    stmt = select(Reseller).where(Reseller.id == reseller_id)
    reseller = await db.scalar(stmt.with_for_update() if lock else stmt)
    if reseller is None:
        raise NotFound("Reseller not found")
    return reseller


async def list_all(db: AsyncSession) -> list[Reseller]:
    return list((await db.scalars(select(Reseller).order_by(Reseller.created_at.desc()))).all())


@dataclass
class Sale:
    commission: ResellerCommission
    reference_id: str
    counted: bool
    username: str | None


async def recent_sales(db: AsyncSession, reseller_id: str) -> list[Sale]:
    rows = await db.execute(
        select(ResellerCommission, VerifiedPayment.reference_id, VerifiedPayment.status, DiscordUser.username)
        .outerjoin(VerifiedPayment, VerifiedPayment.id == ResellerCommission.payment_id)
        .outerjoin(DiscordUser, DiscordUser.discord_id == ResellerCommission.discord_id)
        .where(ResellerCommission.reseller_id == reseller_id)
        .order_by(ResellerCommission.id.desc())
        .limit(RECENT)
    )
    return [Sale(c, reference or "", status == STATUS_COMPLETED, username) for c, reference, status, username in rows]


async def recent_referrals(db: AsyncSession, reseller_id: str) -> list[ResellerReferral]:
    stmt = (
        select(ResellerReferral)
        .where(ResellerReferral.reseller_id == reseller_id)
        .order_by(ResellerReferral.created_at.desc())
        .limit(RECENT)
    )
    return list((await db.scalars(stmt)).all())


@dataclass
class PayoutRow:
    payout: ResellerPayout
    reseller: Reseller
    address_changed: bool


async def list_payouts(
    db: AsyncSession, *, reseller_id: str | None = None, status: str | None = None
) -> list[PayoutRow]:
    stmt = select(ResellerPayout, Reseller).join(Reseller, Reseller.id == ResellerPayout.reseller_id)
    if reseller_id:
        stmt = stmt.where(ResellerPayout.reseller_id == reseller_id)
    if status:
        stmt = stmt.where(ResellerPayout.status == status)
    rows = (await db.execute(stmt.order_by(ResellerPayout.id.desc()).limit(200))).all()

    waiting = [p.reseller_id for p, _ in rows if p.status == PAYOUT_REQUESTED]
    last_paid: dict[str, str] = {}
    if waiting:
        paid = await db.execute(
            select(ResellerPayout.reseller_id, ResellerPayout.address)
            .where(ResellerPayout.reseller_id.in_(waiting), ResellerPayout.status == PAYOUT_PAID)
            .order_by(ResellerPayout.id)
        )
        last_paid = {rid: address for rid, address in paid}
    return [
        PayoutRow(p, r, p.status == PAYOUT_REQUESTED and last_paid.get(r.id, p.address) != p.address) for p, r in rows
    ]


# --- program ----------------------------------------------------------------


async def set_program(db: AsyncSession, ctx: AdminContext, body: ProgramIn) -> Program:
    before = await read_program(db)
    after = Program(rates=dict(body.rates), min_payout=body.min_payout)
    await write_program(db, after, ctx.user.email)
    _audit(db, ctx, "reseller.program.update", "program", before=before.as_dict(), after=after.as_dict())
    await db.commit()
    return await read_program(db)


# --- resellers --------------------------------------------------------------


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _rates_json(rates: dict | None) -> dict[str, str]:
    return {plan: str(rate) for plan, rate in (rates or {}).items()}


async def create(db: AsyncSession, ctx: AdminContext, body: ResellerIn) -> tuple[Reseller, str]:
    """Returns the reseller and their partner-page key, which is not stored."""
    key = secrets.token_urlsafe(32)
    reseller = Reseller(
        code=secrets.token_hex(12),  # until create_invite puts the real one in
        name=body.name,
        discord_id=body.discord_id,
        rates=_rates_json(body.rates),
        note=body.note,
        portal_key_hash=_hash_key(key),
        created_by=ctx.user.email,
    )
    db.add(reseller)
    await db.flush()
    _audit(
        db,
        ctx,
        "reseller.create",
        reseller.id,
        after={
            "name": reseller.name,
            "discord_id": reseller.discord_id,
            "rates": reseller.rates,
        },
    )
    await db.commit()
    return reseller, key


async def update(db: AsyncSession, ctx: AdminContext, reseller_id: str, body: ResellerPatch) -> Reseller:
    reseller = await get(db, reseller_id)
    changes = body.model_dump(exclude_unset=True)
    for required in ("name", "status"):
        if changes.get(required, "") is None:
            del changes[required]
    if "rates" in changes:
        changes["rates"] = _rates_json(changes["rates"])

    before = {field: getattr(reseller, field) for field in changes}
    changes = {field: value for field, value in changes.items() if before[field] != value}
    if not changes:
        return reseller
    for field, value in changes.items():
        setattr(reseller, field, value)
    _audit(db, ctx, "reseller.update", reseller.id, before={f: before[f] for f in changes}, after=changes)
    await db.commit()
    return reseller


async def create_invite(db: AsyncSession, ctx: AdminContext, reseller: Reseller, guild: DiscordGuild | None) -> None:
    """Give the reseller their Discord role and invite, whose code also becomes
    their website code. Raises DiscordError.

    The role is saved as soon as it exists, so a retry after a failed invite
    reuses it instead of leaving unused roles behind in the server.
    """
    if guild is None:
        raise DiscordError("Discord is not connected: set DISCORD_BOT_TOKEN and DISCORD_GUILD_ID.")
    role = await guild.ensure_role(reseller.discord_role_id, f"Invited by {reseller.name}")
    if role != reseller.discord_role_id:
        reseller.discord_role_id = role
        await db.commit()
    code = await guild.create_invite(role)
    _audit(
        db,
        ctx,
        "reseller.invite.create",
        reseller.id,
        before={"invite": reseller.discord_invite_code},
        after={"invite": code, "role_id": role},
    )
    if reseller.discord_invite_code:
        reseller.old_codes = [*(reseller.old_codes or []), reseller.discord_invite_code]
    reseller.discord_invite_code = reseller.code = code
    await db.commit()


async def rotate_portal_key(db: AsyncSession, ctx: AdminContext, reseller_id: str) -> str:
    """A new partner-page key. The old link stops working at once."""
    reseller = await get(db, reseller_id)
    key = secrets.token_urlsafe(32)
    reseller.portal_key_hash = _hash_key(key)
    _audit(db, ctx, "reseller.portal_key.rotate", reseller.id)
    await db.commit()
    return key


async def by_portal_key(db: AsyncSession, key: str) -> Reseller | None:
    return await db.scalar(select(Reseller).where(Reseller.portal_key_hash == _hash_key(key)))


# --- corrections by hand ----------------------------------------------------


async def assign_customer(db: AsyncSession, ctx: AdminContext, reseller_id: str, discord_id: str) -> Reseller:
    """Put a customer under this reseller, taking them from another if needed.

    Applies to future purchases only; past ones are credited one at a time.
    """
    reseller = await get(db, reseller_id)
    referral = await db.get(ResellerReferral, discord_id)
    previous = referral.reseller_id if referral else None
    if previous == reseller.id:
        raise Conflict("This customer already belongs to this reseller")
    if referral is None:
        user = await db.get(DiscordUser, discord_id)
        referral = ResellerReferral(
            discord_id=discord_id, username=user.username[:100] if user and user.username else None
        )
        db.add(referral)
    referral.reseller_id = reseller.id
    referral.source = REFERRAL_MANUAL
    referral.created_at = utcnow()
    _audit(
        db,
        ctx,
        "reseller.referral.assign",
        reseller.id,
        before={"reseller_id": previous},
        after={"reseller_id": reseller.id, "discord_id": discord_id},
    )
    await db.commit()
    return reseller


async def credit_by_hand(db: AsyncSession, ctx: AdminContext, reseller_id: str, reference_id: str) -> Reseller:
    reseller = await get(db, reseller_id)
    payment = await db.scalar(select(VerifiedPayment).where(VerifiedPayment.reference_id == reference_id))
    if payment is None:
        raise NotFound("No transaction has that reference")
    if payment.status != STATUS_COMPLETED:
        raise Conflict(f"That transaction is {payment.status}, not completed")
    try:
        added = await credit_sale(db, reseller, payment, None)
    except ValueError as exc:
        raise Conflict(str(exc)) from None
    if not added:
        raise Conflict("That transaction is already credited to a reseller")
    _audit(db, ctx, "reseller.sale.credit", reseller.id, after={"reference_id": reference_id})
    await db.commit()
    return reseller


async def remove_sale(db: AsyncSession, ctx: AdminContext, reseller_id: str, sale_id: int) -> Reseller:
    """Undo a credit given to the wrong reseller. The transaction is not touched."""
    reseller = await get(db, reseller_id, lock=True)
    commission = await db.get(ResellerCommission, sale_id)
    if commission is None or commission.reseller_id != reseller.id:
        raise NotFound("Sale not found")
    _audit(
        db,
        ctx,
        "reseller.sale.remove",
        reseller.id,
        before={"payment_id": commission.payment_id, "amount": str(commission.amount)},
    )
    await db.delete(commission)
    await db.commit()
    return reseller


# --- payouts ----------------------------------------------------------------


async def request_payout(
    db: AsyncSession, reseller_id: str, method: str, address: str, ctx: AdminContext | None = None
) -> ResellerPayout:
    """Reserve the whole balance for payout. `ctx` is set when an admin opens it."""
    if not valid_address(method, address):
        raise Invalid(f"That is not a valid {METHOD_LABELS[method]}{'' if method == 'BINANCE_PAY' else ' address'}")
    reseller = await get(db, reseller_id, lock=True)
    stats = await stats_of(db, reseller)
    minimum = (await read_program(db)).min_payout
    if stats.requested:
        raise Conflict("A payout is already waiting to be paid")
    if stats.balance < minimum:
        raise Conflict(f"The balance is ${stats.balance}. Payouts start at ${minimum:.2f}")

    payout = ResellerPayout(
        reseller_id=reseller.id,
        amount=stats.balance,
        method=method,
        address=address,
        requested_by=ctx.user.email if ctx else None,
    )
    try:
        async with db.begin_nested():
            db.add(payout)
    except IntegrityError:
        raise Conflict("A payout is already waiting to be paid") from None
    reseller.payout_method, reseller.payout_address = method, address
    details = {"payout_id": payout.id, "amount": str(payout.amount), "method": method, "address": address}
    if ctx:
        _audit(db, ctx, "reseller.payout.request", reseller.id, after=details)
    else:
        audit.record(
            db,
            action="reseller.payout.request",
            actor_email=f"reseller:{reseller.name}",
            entity_type="reseller",
            entity_id=reseller.id,
            after=details,
        )
    await db.commit()
    return payout


async def _open_payout(db: AsyncSession, payout_id: int) -> tuple[ResellerPayout, Reseller]:
    payout = await db.get(ResellerPayout, payout_id)
    if payout is None:
        raise NotFound("Payout not found")
    reseller = await get(db, payout.reseller_id, lock=True)
    await db.refresh(payout)  # another admin may have closed it while we waited for the lock
    if payout.status != PAYOUT_REQUESTED:
        raise Conflict(f"This payout is already {payout.status}")
    return payout, reseller


async def mark_paid(db: AsyncSession, ctx: AdminContext, payout_id: int, tx_reference: str) -> ResellerPayout:
    payout, reseller = await _open_payout(db, payout_id)
    # The request reserved the balance, so below zero means a sale it counted on
    # has been removed since.
    if (await stats_of(db, reseller)).balance < 0:
        raise Conflict(
            "Sales behind this request were removed, so the balance no longer covers it. "
            "Reject it and ask for a new request."
        )
    return await _close(db, ctx, payout, PAYOUT_PAID, tx_reference=tx_reference)


async def reject(db: AsyncSession, ctx: AdminContext, payout_id: int, reason: str) -> ResellerPayout:
    payout, _ = await _open_payout(db, payout_id)
    return await _close(db, ctx, payout, PAYOUT_REJECTED, note=reason)


async def _close(
    db: AsyncSession,
    ctx: AdminContext,
    payout: ResellerPayout,
    status: str,
    *,
    tx_reference: str | None = None,
    note: str | None = None,
) -> ResellerPayout:
    payout.status = status
    payout.resolved_at = utcnow()
    payout.resolved_by = ctx.user.email
    payout.tx_reference = tx_reference
    payout.note = note
    _audit(
        db,
        ctx,
        f"reseller.payout.{status}",
        payout.reseller_id,
        reason=note,
        before={"status": PAYOUT_REQUESTED},
        after={
            "payout_id": payout.id,
            "status": status,
            "amount": str(payout.amount),
            "method": payout.method,
            "address": payout.address,
            "tx_reference": tx_reference,
        },
    )
    await db.commit()
    return payout
