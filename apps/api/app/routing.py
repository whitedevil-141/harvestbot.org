"""Router wiring.

Public (storefront / third-party) routers live in MOUNTS, one table with two
consumers: `website_router` mounts each under the canonical prefix and
`include_legacy_aliases` mounts the same entries a second time at the legacy
prefix. Adding a router here is the only edit needed to get both -- an alias
that must be remembered separately is an alias that eventually gets forgotten.

The admin surface (/api/admin/*) is new and has no legacy paths.
"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI

from app.core.routes import ADMIN, M_GATEWAY, M_SITE, M_SYSTEM, WEBSITE
from app.modules.audit.router import router as audit_router
from app.modules.auth.router import router as auth_router
from app.modules.discord import router as discord_module
from app.modules.discord import webhook
from app.modules.payments.router import router as payments_router
from app.modules.resellers.router import admin_router as resellers_admin_router
from app.modules.resellers.router import partner_router, referral_router
from app.modules.settings.router import admin_router as settings_admin_router
from app.modules.settings.router import public_router as pricing_router
from app.modules.stats.router import router as stats_router
from app.modules.system.admin import router as system_admin_router
from app.modules.system.router import router as system_router
from app.modules.transactions.router import router as transactions_router

MOUNTS = (
    (payments_router, M_SITE),
    (stats_router, M_SITE),
    (discord_module.router, M_GATEWAY),
    (webhook.router, M_GATEWAY),
)

#: Every router that also answers at the prefix it used to live at.
LEGACY_MOUNTS = MOUNTS + ((system_router, M_SYSTEM),)

website_router = APIRouter()
for _router, _mount in MOUNTS:
    website_router.include_router(_router, prefix=_mount.new.removeprefix(WEBSITE))

admin_router = APIRouter()
admin_router.include_router(auth_router)
admin_router.include_router(transactions_router)
admin_router.include_router(audit_router)
admin_router.include_router(system_admin_router)
admin_router.include_router(settings_admin_router)
admin_router.include_router(resellers_admin_router)


def include_routers(app: FastAPI) -> None:
    app.include_router(system_router, prefix="/api")
    app.include_router(website_router, prefix=WEBSITE)
    # New in this version, so no legacy alias: nothing old calls it.
    app.include_router(pricing_router, prefix=WEBSITE)
    app.include_router(partner_router, prefix=WEBSITE)
    app.include_router(referral_router, prefix=WEBSITE)
    app.include_router(admin_router, prefix=ADMIN)


def include_legacy_aliases(app: FastAPI) -> None:
    """Serve every public router a second time at its pre-split prefix.

    Registering the same APIRouter twice is safe: include_router copies each
    route, and FastAPI derives unique ids from name+path+method.
    include_in_schema=False keeps /docs showing one path per operation.
    """
    for router, mount in LEGACY_MOUNTS:
        app.include_router(router, prefix=mount.legacy, include_in_schema=False)
