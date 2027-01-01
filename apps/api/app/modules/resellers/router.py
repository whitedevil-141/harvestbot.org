"""Resellers: the admin side at /api/admin/resellers, and each partner's own page
at /api/website/partner.

A partner signs in with the secret key in their private link, sent as a bearer
token. It is not a cookie, so there is nothing for another site to ride on.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.base import aware
from app.db.models import Reseller, ResellerPayout
from app.db.session import get_session
from app.integrations.discord_guild import DiscordError
from app.integrations.notifications import spawn
from app.modules.auth.deps import AdminContext, require_admin
from app.modules.payments import plans
from app.modules.resellers import service
from app.modules.resellers.attribution import sync_members
from app.modules.resellers.clicks import click, history
from app.modules.resellers.program import Program, commission_on, read_program
from app.modules.resellers.schemas import (
    AdminPayoutOut,
    AdminSaleOut,
    ClickIn,
    ClickOut,
    CreditSaleIn,
    PartnerClicksOut,
    PartnerOut,
    PayoutIn,
    PayoutOut,
    PayoutPaidIn,
    PayoutRejectIn,
    PayoutStatus,
    PlanRate,
    PortalLinkOut,
    ProgramIn,
    ProgramOut,
    ReferralIn,
    ReferralOut,
    ResellerCreated,
    ResellerDetail,
    ResellerIn,
    ResellerListOut,
    ResellerOut,
    ResellerPatch,
    ResellerStats,
    SaleOut,
    SyncOut,
)
from app.modules.resellers.wallets import METHOD_LABELS

admin_router = APIRouter(prefix="/resellers", tags=["admin:resellers"], dependencies=[Depends(require_admin)])
partner_router = APIRouter(prefix="/partner", tags=["partner"])
referral_router = APIRouter(prefix="/referral", tags=["partner"])


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except service.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    except service.Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except service.Invalid as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    except DiscordError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None


# --- shaping ----------------------------------------------------------------


def _rates(program: Program, reseller: Reseller | None = None) -> list[PlanRate]:
    out = []
    for plan in plans.price_list(plans.current_mode()):
        rate = program.rate_for(reseller, plan["id"]) if reseller else program.rates[plan["id"]]
        out.append(
            PlanRate(
                plan_id=plan["id"],
                label=plan["label"],
                price=plan["price"],
                rate_pct=rate,
                commission=commission_on(plan["price"], rate),
            )
        )
    return out


def _stats(s: service.Stats) -> ResellerStats:
    return ResellerStats(**vars(s), balance=s.balance)


def _referral_url(settings: Settings, reseller: Reseller) -> str | None:
    """None until the invite exists: both links carry the invite's code."""
    return f"{settings.site_url.rstrip('/')}/?ref={reseller.code}" if reseller.discord_invite_code else None


def _portal_url(settings: Settings, key: str) -> str:
    # After the #, so the key never reaches a server log or a Referer header.
    return f"{settings.site_url.rstrip('/')}/partner/#key={key}"


def _join_url(settings: Settings, reseller: Reseller) -> str | None:
    return f"{settings.site_url.rstrip('/')}/join/?ref={reseller.code}" if reseller.discord_invite_code else None


def _invite_url(reseller: Reseller) -> str | None:
    return f"https://discord.gg/{reseller.discord_invite_code}" if reseller.discord_invite_code else None


def _reseller(settings: Settings, program: Program, r: Reseller, s: service.Stats) -> ResellerOut:
    return ResellerOut(
        id=r.id,
        code=r.discord_invite_code,
        name=r.name,
        status=r.status,
        discord_id=r.discord_id,
        rates=_rates(program, r),
        custom_rates={plan: float(rate) for plan, rate in (r.rates or {}).items()},
        note=r.note,
        referral_url=_referral_url(settings, r),
        join_url=_join_url(settings, r),
        invite_url=_invite_url(r),
        created_at=aware(r.created_at),
        created_by=r.created_by,
        stats=_stats(s),
    )


def _sale(sale: service.Sale) -> dict:
    c = sale.commission
    return {
        "id": c.id,
        "created_at": aware(c.created_at),
        "plan": plans.plan_name(c.plan_id),
        "sale_amount": c.sale_amount,
        "rate_pct": c.rate_pct,
        "commission": c.amount,
        "counted": sale.counted,
    }


def _payout(p: ResellerPayout) -> dict:
    return {
        "id": p.id,
        "amount": p.amount,
        "method": p.method,
        "address": p.address,
        "status": p.status,
        "requested_at": aware(p.requested_at),
        "resolved_at": aware(p.resolved_at),
        "tx_reference": p.tx_reference,
        "note": p.note,
    }


def _admin_payout(row: service.PayoutRow) -> AdminPayoutOut:
    return AdminPayoutOut(
        **_payout(row.payout),
        reseller_id=row.reseller.id,
        reseller_name=row.reseller.name,
        reseller_code=row.reseller.discord_invite_code,
        requested_by=row.payout.requested_by,
        resolved_by=row.payout.resolved_by,
        address_changed=row.address_changed,
    )


async def _detail(db: AsyncSession, settings: Settings, r: Reseller) -> ResellerDetail:
    return ResellerDetail(
        reseller=_reseller(settings, await read_program(db), r, await service.stats_of(db, r)),
        sales=[
            AdminSaleOut(
                **_sale(s), reference_id=s.reference_id, discord_id=s.commission.discord_id, username=s.username
            )
            for s in await service.recent_sales(db, r.id)
        ],
        referrals=[
            ReferralOut(discord_id=x.discord_id, username=x.username, source=x.source, created_at=aware(x.created_at))
            for x in await service.recent_referrals(db, r.id)
        ],
        payouts=[_admin_payout(row) for row in await service.list_payouts(db, reseller_id=r.id)],
        payout_method=r.payout_method,
        payout_address=r.payout_address,
    )


def _guild(request: Request):
    return getattr(request.app.state, "guild", None)


def _announce(request: Request, title: str, description: str, payout: ResellerPayout, by: str) -> None:
    notifier = getattr(request.app.state, "notifier", None)
    if notifier is None or not notifier.configured:
        return
    fields = [
        {"name": "By", "value": by, "inline": True},
        {"name": "Amount (USDT)", "value": str(payout.amount), "inline": True},
        {"name": "Method", "value": METHOD_LABELS[payout.method], "inline": True},
        {"name": "Send To", "value": f"`{payout.address}`", "inline": False},
    ]
    if payout.tx_reference:
        fields.append({"name": "Payment Reference", "value": f"`{payout.tx_reference}`", "inline": False})
    if payout.note:
        fields.append({"name": "Reason", "value": payout.note, "inline": False})
    spawn(notifier.security_event(title, description, fields))


# --- admin: program, payouts, sync (before /{reseller_id}, or it would match) ---


async def _program_out(request: Request, db: AsyncSession) -> ProgramOut:
    program = await read_program(db)
    return ProgramOut(
        rates=_rates(program),
        min_payout=program.min_payout,
        configured=program.configured,
        discord_ready=_guild(request) is not None,
    )


@admin_router.get("/program", response_model=ProgramOut)
async def get_program(request: Request, db: AsyncSession = Depends(get_session)) -> ProgramOut:
    return await _program_out(request, db)


@admin_router.put("/program", response_model=ProgramOut)
async def put_program(
    body: ProgramIn,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> ProgramOut:
    """Default commission per plan and the payout minimum. Applies to future sales."""
    await service.set_program(db, ctx, body)
    return await _program_out(request, db)


@admin_router.get("/payouts", response_model=list[AdminPayoutOut])
async def list_payouts(
    payout_status: PayoutStatus | None = None, db: AsyncSession = Depends(get_session)
) -> list[AdminPayoutOut]:
    return [_admin_payout(row) for row in await service.list_payouts(db, status=payout_status)]


@admin_router.post("/payouts/{payout_id}/pay", response_model=PayoutOut)
async def pay_payout(
    payout_id: int,
    body: PayoutPaidIn,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> PayoutOut:
    """Record that the crypto has been sent. This does not send anything itself."""
    with _errors():
        payout = await service.mark_paid(db, ctx, payout_id, body.tx_reference)
    _announce(request, "Reseller Payout Paid", "A payout was marked as sent.", payout, ctx.user.email)
    return PayoutOut(**_payout(payout))


@admin_router.post("/payouts/{payout_id}/reject", response_model=PayoutOut)
async def reject_payout(
    payout_id: int,
    body: PayoutRejectIn,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> PayoutOut:
    with _errors():
        payout = await service.reject(db, ctx, payout_id, body.reason)
    _announce(request, "Reseller Payout Rejected", "The amount went back to their balance.", payout, ctx.user.email)
    return PayoutOut(**_payout(payout))


@admin_router.post("/sync", response_model=SyncOut)
async def sync_now(request: Request) -> SyncOut:
    """Look for members who joined through a reseller invite, now."""
    guild = _guild(request)
    with _errors():
        if guild is None:
            raise DiscordError("Discord is not connected: set DISCORD_BOT_TOKEN and DISCORD_GUILD_ID.")
        return SyncOut(added=await sync_members(request.app.state.sessionmaker, guild))


# --- admin: resellers -------------------------------------------------------


@admin_router.get("", response_model=ResellerListOut)
async def list_resellers(
    db: AsyncSession = Depends(get_session), settings: Settings = Depends(get_settings)
) -> ResellerListOut:
    resellers = await service.list_all(db)
    stats = await service.stats_for(db, [r.id for r in resellers])
    program = await read_program(db)
    return ResellerListOut(
        items=[_reseller(settings, program, r, stats[r.id]) for r in resellers],
        owed=sum(max(s.balance + s.requested, 0) for s in stats.values()),
        open_payouts=sum(1 for s in stats.values() if s.requested),
    )


@admin_router.post("", response_model=ResellerCreated, status_code=status.HTTP_201_CREATED)
async def create_reseller(
    body: ResellerIn,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ResellerCreated:
    with _errors():
        reseller, key = await service.create(db, ctx, body)
    # The reseller is saved first. If Discord is down they still have a website
    # link, and the invite can be created later from their page.
    invite_error = None
    try:
        await service.create_invite(db, ctx, reseller, _guild(request))
    except DiscordError as exc:
        invite_error = str(exc)
    return ResellerCreated(
        reseller=_reseller(settings, await read_program(db), reseller, service.Stats()),
        portal_url=_portal_url(settings, key),
        invite_error=invite_error,
    )


@admin_router.get("/{reseller_id}", response_model=ResellerDetail)
async def get_reseller(
    reseller_id: str, db: AsyncSession = Depends(get_session), settings: Settings = Depends(get_settings)
) -> ResellerDetail:
    with _errors():
        return await _detail(db, settings, await service.get(db, reseller_id))


@admin_router.patch("/{reseller_id}", response_model=ResellerDetail)
async def patch_reseller(
    reseller_id: str,
    body: ResellerPatch,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ResellerDetail:
    with _errors():
        return await _detail(db, settings, await service.update(db, ctx, reseller_id, body))


@admin_router.post("/{reseller_id}/invite", response_model=ResellerDetail)
async def new_invite(
    reseller_id: str,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ResellerDetail:
    """Create the Discord invite, or replace it. Members already tracked stay tracked."""
    with _errors():
        reseller = await service.get(db, reseller_id)
        await service.create_invite(db, ctx, reseller, _guild(request))
        return await _detail(db, settings, reseller)


@admin_router.post("/{reseller_id}/portal-key", response_model=PortalLinkOut)
async def new_portal_key(
    reseller_id: str,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> PortalLinkOut:
    """Issue a new private link. The previous one stops working."""
    with _errors():
        return PortalLinkOut(portal_url=_portal_url(settings, await service.rotate_portal_key(db, ctx, reseller_id)))


@admin_router.post("/{reseller_id}/referrals", response_model=ResellerDetail)
async def assign_customer(
    reseller_id: str,
    body: ReferralIn,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ResellerDetail:
    """Put a customer under this reseller by hand. Affects future purchases."""
    with _errors():
        return await _detail(db, settings, await service.assign_customer(db, ctx, reseller_id, body.discord_id))


@admin_router.post("/{reseller_id}/sales", response_model=ResellerDetail)
async def credit_sale(
    reseller_id: str,
    body: CreditSaleIn,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ResellerDetail:
    """Credit an existing transaction to this reseller, at their current rate."""
    with _errors():
        return await _detail(db, settings, await service.credit_by_hand(db, ctx, reseller_id, body.reference_id))


@admin_router.delete("/{reseller_id}/sales/{sale_id}", response_model=ResellerDetail)
async def remove_sale(
    reseller_id: str,
    sale_id: int,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ResellerDetail:
    """Take back one commission. The customer's transaction is not changed."""
    with _errors():
        return await _detail(db, settings, await service.remove_sale(db, ctx, reseller_id, sale_id))


@admin_router.post("/{reseller_id}/payouts", response_model=PayoutOut, status_code=status.HTTP_201_CREATED)
async def open_payout(
    reseller_id: str,
    body: PayoutIn,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> PayoutOut:
    """Open a payout on the reseller's behalf, under the same rules as their own request."""
    with _errors():
        return PayoutOut(**_payout(await service.request_payout(db, reseller_id, body.method, body.address, ctx)))


# --- the partner's own page -------------------------------------------------


async def current_partner(request: Request, db: AsyncSession = Depends(get_session)) -> Reseller:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    reseller = await service.by_portal_key(db, key.strip()) if scheme.lower() == "bearer" and key.strip() else None
    if reseller is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "This partner link is not valid. Ask for a new one.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return reseller


async def _partner_out(db: AsyncSession, settings: Settings, r: Reseller) -> PartnerOut:
    program = await read_program(db)
    return PartnerOut(
        name=r.name,
        code=r.discord_invite_code,
        status=r.status,
        referral_url=_referral_url(settings, r),
        join_url=_join_url(settings, r),
        invite_url=_invite_url(r),
        rates=_rates(program, r),
        min_payout=program.min_payout,
        stats=_stats(await service.stats_of(db, r)),
        sales=[SaleOut(**_sale(s)) for s in await service.recent_sales(db, r.id)],
        payouts=[PayoutOut(**_payout(row.payout)) for row in await service.list_payouts(db, reseller_id=r.id)],
        payout_method=r.payout_method,
        payout_address=r.payout_address,
    )


@partner_router.get("/me", response_model=PartnerOut)
async def partner_me(
    response: Response,
    reseller: Reseller = Depends(current_partner),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> PartnerOut:
    response.headers["Cache-Control"] = "no-store"
    return await _partner_out(db, settings, reseller)


@partner_router.get("/clicks", response_model=PartnerClicksOut)
async def partner_clicks(
    response: Response,
    days: int = Query(30, ge=1, le=365, description="How many UTC days to return, today included"),
    reseller: Reseller = Depends(current_partner),
    db: AsyncSession = Depends(get_session),
) -> PartnerClicksOut:
    """Clicks on the partner's own links, day by day. Only their own: the
    reseller comes from the key, never from the request."""
    response.headers["Cache-Control"] = "no-store"
    return PartnerClicksOut(**await history(db, reseller.id, days))


@partner_router.post("/payouts", response_model=PartnerOut, status_code=status.HTTP_201_CREATED)
async def partner_request_payout(
    body: PayoutIn,
    request: Request,
    reseller: Reseller = Depends(current_partner),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> PartnerOut:
    """Ask for the whole balance to be paid out."""
    with _errors():
        payout = await service.request_payout(db, reseller.id, body.method, body.address)
    _announce(
        request,
        "Reseller Payout Requested",
        "Open Resellers, then Payouts, in the dashboard to pay it.",
        payout,
        reseller.name,
    )
    return await _partner_out(db, settings, reseller)


# --- link clicks (public) ---------------------------------------------------


@referral_router.post("/click", response_model=ClickOut)
async def referral_click(body: ClickIn, db: AsyncSession = Depends(get_session)) -> ClickOut:
    """Someone opened a reseller's link. The invite comes from our records, never
    from the address, so /join cannot be used to send people to other servers."""
    invite = await click(db, body.code, body.link, body.new_visitor)
    return ClickOut(invite_url=f"https://discord.gg/{invite}" if invite else None)
