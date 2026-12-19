"""The gateway's shared-secret guard for the operator surface.

`require_api_key` used to live here too, for the AI support bot's channel API.
It went with the bot to whitedevil-141/harvestbot-chatbot: it resolved keys
through the container's ApiKeyStore, which this service no longer builds, so
leaving it behind would have been a dependency on a store that is never
populated -- an auth check that fails closed for the wrong reason.
"""
from __future__ import annotations

import hmac

from fastapi import Depends, Header, HTTPException, Query, status

from app.core.config import Settings, get_settings


async def require_app_secret(
    app_secret: str | None = Query(default=None),
    x_app_secret: str | None = Header(default=None, alias="X-App-Secret"),
    settings: Settings = Depends(get_settings),
) -> None:
    """The gateway's legacy shared-secret guard.

    Kept because existing callers (the site's admin view, operator scripts)
    pass ?app_secret= and cannot all be changed at once. Three differences
    from the original:

    * The secret comes from PAYMENT_APP_SECRET rather than a literal in
      source. The old value is in git history and must be rotated.
    * Comparison is constant-time. The original used `!=`.
    * An X-App-Secret header is accepted as an alternative, giving callers a
      migration path off query strings — which land in access logs, browser
      history and Referer headers.

    A blank configured secret fails closed rather than matching "".
    """
    expected = settings.payment_app_secret
    supplied = x_app_secret or app_secret or ""
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
