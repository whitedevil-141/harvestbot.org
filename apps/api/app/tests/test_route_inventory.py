"""Frozen route inventory.

URL compatibility is a hard requirement: the site's frontend, the Discord bot,
Discord's registered OAuth redirect and the payment provider's webhook all
target these exact paths. A rename is not a refactor here, it is an outage, so
the surface is pinned rather than left to review.

The AI support bot that used to be mounted under /api/chatbot now lives in
whitedevil-141/harvestbot-chatbot and is deployed separately, so nothing under
that prefix is served here anymore. What remains is the payment gateway: its
canonical /api/website surface, the legacy aliases four external callers still
hardcode, and the shared process/admin routes.
"""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute, iter_route_contexts

from app.core.routes import M_GATEWAY, M_SITE, M_SYSTEM
from app.main import create_app

ALL_MOUNTS = (M_SITE, M_GATEWAY, M_SYSTEM)

# The legacy paths external callers still target. Do not edit to make a test
# pass: a diff here means a live caller is about to break.
LEGACY_ROUTES = {
    ("GET", "/api/auth/discord/callback"),
    ("GET", "/api/auth/discord/login"),
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/stats"),
    ("GET", "/api/v1/vars/resources"),
    ("POST", "/api/payment/webhook"),
    ("POST", "/api/v1/payments/USDTtoLTC"),
    ("POST", "/api/v1/payments/verify"),
}

# The canonical surface: what /docs advertises and what new callers should
# target. Legacy paths above are still served, but hidden.
WEBSITE_ROUTES = {
    ("POST", "/api/website/payments/USDTtoLTC"),
    ("POST", "/api/website/payments/verify"),
    ("GET", "/api/website/stats"),
    ("GET", "/api/website/vars/resources"),
    ("GET", "/api/website/auth/discord/callback"),
    ("GET", "/api/website/auth/discord/login"),
    ("POST", "/api/website/payment/webhook"),
    # New: no legacy twin, nothing old calls it.
    ("GET", "/api/website/pricing"),
    ("GET", "/api/website/partner/me"),
    ("GET", "/api/website/partner/clicks"),
    ("POST", "/api/website/partner/payouts"),
    ("POST", "/api/website/referral/click"),
}

# Registered directly on the app rather than through a public router, so these
# have no legacy alias and need no canonical twin. Everything under /api/admin is
# new in this version, session-authenticated, and has no legacy path.
SHARED_ROUTES = {
    ("GET", "/api/health"),
    ("GET", "/"),
}

ADMIN_ROUTES = {
    ("POST", "/api/admin/auth/login"),
    ("POST", "/api/admin/auth/logout"),
    ("POST", "/api/admin/auth/logout-all"),
    ("GET", "/api/admin/auth/me"),
    ("POST", "/api/admin/auth/change-password"),
    ("GET", "/api/admin/auth/sessions"),
    ("DELETE", "/api/admin/auth/sessions/{session_id}"),
    ("POST", "/api/admin/auth/totp/setup"),
    ("POST", "/api/admin/auth/totp/enable"),
    ("POST", "/api/admin/auth/totp/disable"),
    ("GET", "/api/admin/transactions"),
    ("POST", "/api/admin/transactions"),
    ("GET", "/api/admin/transactions/export.csv"),
    ("GET", "/api/admin/transactions/{tx_id}"),
    ("POST", "/api/admin/transactions/{tx_id}/void"),
    ("POST", "/api/admin/transactions/{tx_id}/restore"),
    ("GET", "/api/admin/overview"),
    ("GET", "/api/admin/audit"),
    ("GET", "/api/admin/system/binance"),
    ("GET", "/api/admin/settings/pricing"),
    ("PUT", "/api/admin/settings/pricing"),
    ("GET", "/api/admin/resellers"),
    ("POST", "/api/admin/resellers"),
    ("GET", "/api/admin/resellers/program"),
    ("PUT", "/api/admin/resellers/program"),
    ("GET", "/api/admin/resellers/payouts"),
    ("POST", "/api/admin/resellers/payouts/{payout_id}/pay"),
    ("POST", "/api/admin/resellers/payouts/{payout_id}/reject"),
    ("POST", "/api/admin/resellers/sync"),
    ("GET", "/api/admin/resellers/{reseller_id}"),
    ("PATCH", "/api/admin/resellers/{reseller_id}"),
    ("POST", "/api/admin/resellers/{reseller_id}/invite"),
    ("POST", "/api/admin/resellers/{reseller_id}/portal-key"),
    ("POST", "/api/admin/resellers/{reseller_id}/referrals"),
    ("POST", "/api/admin/resellers/{reseller_id}/sales"),
    ("DELETE", "/api/admin/resellers/{reseller_id}/sales/{sale_id}"),
    ("POST", "/api/admin/resellers/{reseller_id}/payouts"),
}

# Retired with the old admin model: the X-App-Secret-era endpoints and the
# unauthenticated debug probe. They must not come back by accident.
RETIRED_ROUTES = {
    ("GET", "/api/website/admin/verified_payments"),
    ("POST", "/api/website/admin/verified_payments"),
    ("GET", "/api/v1/admin/verified_payments"),
    ("POST", "/api/v1/admin/verified_payments"),
    ("GET", "/debug/binance"),
    ("GET", "/api/admin/auth/check"),
}

NEW_ROUTES = WEBSITE_ROUTES | SHARED_ROUTES | ADMIN_ROUTES


def _all_routes(app) -> set[tuple[str, str, bool]]:
    """(method, path, in_schema) for every route, aliases included.

    Neither obvious approach works here.

    app.routes is not usable: FastAPI >= 0.135 stores included routers as lazy
    `_IncludedRouter` placeholders, so a guard written against it passes while
    asserting almost nothing.

    app.openapi() sees exactly the routes we deliberately hide: the legacy
    aliases are registered with include_in_schema=False, so a spec-derived
    inventory cannot assert the compatibility layer exists — the single most
    important thing this file guards.

    iter_route_contexts is the flattening helper get_openapi() itself calls,
    and is the only thing that sees both. It is not a documented API, so
    fastapi is pinned in requirements.lock.txt and test_the_flattener_works
    below fails loudly rather than letting this quietly return an empty set.
    """
    return {
        (method, ctx.path_format, ctx.include_in_schema)
        for ctx in iter_route_contexts(app.routes)
        if isinstance(ctx.original_route, APIRoute)
        for method in ctx.methods
    }


@pytest.fixture(scope="module")
def app():
    return create_app()


@pytest.fixture(scope="module")
def routes(app) -> set[tuple[str, str]]:
    """Everything served, whether or not it is documented."""
    return {(method, path) for method, path, _ in _all_routes(app)}


@pytest.fixture(scope="module")
def documented(app) -> set[tuple[str, str]]:
    """Only what appears in the OpenAPI spec — the supported surface."""
    spec = app.openapi()
    return {(method.upper(), path) for path, operations in spec.get("paths", {}).items() for method in operations}


def test_the_flattener_works(app, routes):
    """Guards the private API every other test in this file rests on.

    Without this, a FastAPI upgrade that renames or reshapes
    iter_route_contexts turns the rest of this module into a vacuous pass.
    """
    assert len(routes) >= 30
    assert ("GET", "/api/v1/health") in routes


@pytest.mark.parametrize("method,path", sorted(LEGACY_ROUTES))
def test_legacy_route_still_served(routes, method, path):
    """The outage guard. Every external caller must still get an answer."""
    assert (method, path) in routes, f"{method} {path} was lost"


@pytest.mark.parametrize("method,path", sorted(NEW_ROUTES))
def test_canonical_route_is_documented(documented, method, path):
    assert (method, path) in documented, f"{method} {path} is missing from /docs"


def test_legacy_routes_are_hidden(app):
    """Aliases must not appear in the spec, or /docs lists everything twice."""
    in_schema = {(method, path) for method, path, shown in _all_routes(app) if shown}
    leaked = LEGACY_ROUTES & in_schema
    assert not leaked, f"legacy paths are still advertised: {sorted(leaked)}"


def test_no_unexpected_routes(documented):
    """New public surface should be a deliberate act, not a side effect."""
    unexpected = documented - NEW_ROUTES
    assert not unexpected, f"undeclared routes appeared: {sorted(unexpected)}"


def test_the_versioned_prefix_is_gone_from_the_spec(documented):
    """What actually enforces the split going forward.

    /api/v1 is still served, but only as a hidden alias. A new endpoint added
    under it — or a canonical route accidentally left behind — shows up here.
    """
    survivors = sorted(path for _, path in documented if path.startswith("/api/v1"))
    assert not survivors, f"/api/v1 is still advertised: {survivors}"


@pytest.mark.parametrize("method,path", sorted(RETIRED_ROUTES))
def test_retired_route_is_gone(routes, method, path):
    assert (method, path) not in routes, f"{method} {path} is served again"


def test_every_legacy_route_has_a_canonical_twin():
    """Structural check on the alias layer, derived rather than hand-listed.

    Rewriting each legacy path through the mount table must land on a route
    that actually exists. Catches both halves of the failure: a rename that
    forgot its alias, and an alias pointing at nothing.

    The rewrite is one-to-many, so this asserts "some mount explains it"
    rather than picking one. /api/v1 alone fans out to two canonical prefixes —
    M_SITE (payments, stats) and M_SYSTEM (health) — and nothing in the path
    itself says which, since the split was by owning product rather than by URL
    shape. Longest-prefix matching would silently pick the wrong one.
    """
    for method, path in sorted(LEGACY_ROUTES):
        twins = {mount.new + path.removeprefix(mount.legacy) for mount in ALL_MOUNTS if path.startswith(mount.legacy)}
        found = twins & {p for m, p in NEW_ROUTES if m == method}
        assert found, f"{method} {path} maps to none of {sorted(twins)}"


def test_counts(app, documented):
    """Documents the shape: the canonical surface plus the hidden legacy aliases."""
    assert len(documented) == len(NEW_ROUTES)

    hidden = {(m, p) for m, p, shown in _all_routes(app) if not shown}
    assert len(hidden) == len(LEGACY_ROUTES) == 8
