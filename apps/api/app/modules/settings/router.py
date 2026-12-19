"""Pricing mode: an admin endpoint to read and change it, and a public read.

The admin routes live under /api/admin/settings; the public one is
/api/website/pricing so the static site can show the prices that are accepted.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.integrations.notifications import spawn
from app.modules.auth.deps import AdminContext, require_admin
from app.modules.payments import plans
from app.modules.settings import service
from app.modules.settings.schemas import PricingIn, PricingModeOption, PricingOut, PublicPricingOut

admin_router = APIRouter(prefix="/settings", tags=["admin:settings"], dependencies=[Depends(require_admin)])
public_router = APIRouter(tags=["pricing"])

_OPTIONS = [
    PricingModeOption(
        mode="promo",
        label="Promo",
        description="Sale prices only. Regular prices are refused.",
        prices=sorted(plans.PROMO_DAYS_MAP),
    ),
    PricingModeOption(
        mode="regular",
        label="Regular",
        description="Regular prices only. Sale prices are refused.",
        prices=sorted(plans.REGULAR_DAYS_MAP),
    ),
    PricingModeOption(
        mode="both",
        label="Both",
        description="Either list is accepted. The site shows the sale prices.",
        prices=sorted(plans.DAYS_MAP),
    ),
]


def _out(state: service.PricingState) -> PricingOut:
    return PricingOut(
        mode=state.mode,
        source=state.source,
        env_default=state.env_default,
        updated_at=state.updated_at,
        updated_by=state.updated_by,
        plans=plans.price_list(state.mode),
        options=_OPTIONS,
    )


@admin_router.get("/pricing", response_model=PricingOut)
async def get_pricing(db: AsyncSession = Depends(get_session)) -> PricingOut:
    return _out(await service.read_pricing(db))


@admin_router.put("/pricing", response_model=PricingOut)
async def put_pricing(
    body: PricingIn,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> PricingOut:
    state, previous = await service.set_pricing_mode(db, ctx, body.mode, body.reason)
    if previous != state.mode:
        notifier = getattr(request.app.state, "notifier", None)
        if notifier is not None and notifier.configured:
            fields = [
                {"name": "Changed By", "value": ctx.user.email[:100], "inline": True},
                {"name": "From", "value": previous, "inline": True},
                {"name": "To", "value": state.mode, "inline": True},
                {
                    "name": "Accepted Prices (USDT)",
                    "value": ", ".join(str(p) for p in sorted(plans.active_days_map(state.mode))),
                    "inline": False,
                },
            ]
            if body.reason:
                fields.append({"name": "Reason", "value": body.reason, "inline": False})
            spawn(
                notifier.security_event("Pricing Mode Changed", "Checkout now accepts a different price list.", fields)
            )
    return _out(state)


@public_router.get("/pricing", response_model=PublicPricingOut)
async def public_pricing(request: Request, response: Response) -> PublicPricingOut:
    """Public and unauthenticated: the same numbers the checkout page shows."""
    await service.sync_pricing_mode(request.app.state.sessionmaker)
    # Short, so a dashboard change shows up quickly while the API is not hit per view.
    response.headers["Cache-Control"] = "public, max-age=15"
    mode = plans.current_mode()
    return PublicPricingOut(mode=mode, plans=plans.price_list(mode))
