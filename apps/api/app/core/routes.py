"""Where each router is mounted, and the legacy prefix it replaced.

Single source of truth for the prefix layout. The router wiring
(app/api/website/router.py, app/main.py) and the rate limiter's exact-path
table are both derived from this, so a prefix can only be changed in one place.

Every old path is still served — see `_include_legacy_aliases` in app/main.py.
That is not a courtesy. Four clients hardcode these paths, and two of them are
changed by someone other than us:

* Discord's registered OAuth redirect URI (their developer portal)
* the payment provider's configured webhook URL
* the site's frontend, and the Discord bot

The AI support bot used to be mounted here too, under /api/chatbot. It now
lives in whitedevil-141/harvestbot-chatbot and is deployed separately, so
nothing under that prefix is answered by this service.

This module lives in app.core rather than app.api because app.core.rate_limit
consumes it, and a core -> api import would invert the layering.
"""
from __future__ import annotations

from typing import NamedTuple

WEBSITE = "/api/website"


class Mount(NamedTuple):
    """A router's canonical prefix plus the one it is still aliased at."""

    new: str
    legacy: str

    def paths(self, suffix: str) -> tuple[str, str]:
        """Both absolute paths a logical route answers on."""
        return (self.new + suffix, self.legacy + suffix)


# --- website ---------------------------------------------------------------
# Payments, stats, and the X-App-Secret operator surface.
M_SITE = Mount(WEBSITE, "/api/v1")

# Discord OAuth and the payment webhook. These never had a /v1 segment, which
# is why one group needs two legacy prefixes and a single global old -> new
# substitution cannot express this scheme.
#
# Both legacy paths are registered outside this repo and neither fails loudly
# if dropped: a redirect_uri that no longer matches makes Discord return the
# 400, not us, and a webhook posted to a dead path means silently unfulfilled
# paid orders. Do not remove this alias.
M_GATEWAY = Mount(WEBSITE, "/api")

# --- shared ----------------------------------------------------------------
# Liveness only, so it belongs to neither product: it describes the process.
# Dockerfile still probes the legacy path.
M_SYSTEM = Mount("/api", "/api/v1")
