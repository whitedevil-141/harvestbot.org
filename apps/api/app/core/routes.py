"""Where each router is mounted, and the legacy prefix it replaced.

Single source of truth for the prefix layout. The router wiring
(app/routing.py) and the rate limiter's exact-path table are both derived from
this, so a prefix can only be changed in one place.

Every old path is still served. That is not a courtesy: some callers are
configured outside this repo and fail silently if a path disappears --

* Discord's registered OAuth redirect URI (their developer portal)
* the payment provider's configured webhook URL
* the Discord bot and older builds of the site

A redirect was rejected as the alternative: a 308 changes the status code that
uptime monitors and the site's JS already assert on.
"""

from __future__ import annotations

from typing import NamedTuple

WEBSITE = "/api/website"
ADMIN = "/api/admin"


class Mount(NamedTuple):
    """A router's canonical prefix plus the one it is still aliased at."""

    new: str
    legacy: str

    def paths(self, suffix: str) -> tuple[str, str]:
        """Both absolute paths a logical route answers on."""
        return (self.new + suffix, self.legacy + suffix)


# Payments and stats.
M_SITE = Mount(WEBSITE, "/api/v1")

# Discord OAuth and the payment webhook never had a /v1 segment, so one group
# needs a different legacy prefix. Both legacy paths are registered with third
# parties; dropping either makes Discord (400) or the provider (silently
# unfulfilled orders) fail, not us.
M_GATEWAY = Mount(WEBSITE, "/api")

# Liveness describes the process, so it belongs to neither group.
M_SYSTEM = Mount("/api", "/api/v1")
