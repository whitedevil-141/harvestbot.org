"""Payment error types."""

from __future__ import annotations


class GiftCardShortfallError(Exception):
    """Gift cards were redeemed (irreversibly) but did not add up to a plan.

    Carries the redeemed total so the caller can be told how much was taken.
    """

    def __init__(self, redeemed_total):
        super().__init__(f"gift cards redeemed but short: {redeemed_total}")
        self.redeemed_total = redeemed_total


class PaymentVerificationError(Exception):
    """A payment could not be verified, with a caller-safe reason.

    `detail` is surfaced to the API client, so it must never carry provider
    credentials or raw upstream payloads.
    """

    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
