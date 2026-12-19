"""Website routes: payments, stats, Discord OAuth, the payment webhook.

Everything the storefront and its operators call.
"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.website.endpoints import discord, ops_admin, payments, stats, webhook
from app.core.routes import M_GATEWAY, M_SITE, WEBSITE

# (router, mount). One table, two consumers: website_router below mounts each
# entry under the group prefix, and app.main mounts the same entries a second
# time at mount.legacy. Adding a router here is the only edit needed to get
# both, which is the point — an alias that has to be remembered separately is
# an alias that eventually gets forgotten.
MOUNTS = (
    (payments.router, M_SITE),
    (stats.router, M_SITE),
    (ops_admin.router, M_SITE),
    (discord.router, M_GATEWAY),
    (webhook.router, M_GATEWAY),
)

website_router = APIRouter()
for _router, _mount in MOUNTS:
    website_router.include_router(_router, prefix=_mount.new.removeprefix(WEBSITE))
