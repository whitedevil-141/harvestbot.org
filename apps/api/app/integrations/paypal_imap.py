"""PayPal payment confirmation by reading the notification mailbox.

imaplib is blocking and has no async equivalent, so every call here must be
reached through run_blocking(). Called directly from a route it would stall the
event loop for the duration of an IMAP round trip — which, after the merge,
also stalls every in-flight chat turn.
"""

from __future__ import annotations

import email
import imaplib
import re

from app.core.logging import get_logger

log = get_logger(__name__)

_AMOUNT_RE = re.compile(
    r"Amount received.*?(?:\$|€|£)?\s?([0-9]+[.,][0-9]{2})",
    re.IGNORECASE | re.DOTALL,
)


class PayPalMailbox:
    """Looks up a received amount by PayPal transaction id."""

    def __init__(self, server: str, user: str, password: str):
        self._server = server
        self._user = user
        self._password = password

    @property
    def configured(self) -> bool:
        return bool(self._server and self._user and self._password)

    def amount_for_transaction(self, paypal_tx_id: str) -> float | None:
        """Return the amount received for a transaction id, or None.

        Blocking. Call via run_blocking().
        """
        if not self.configured:
            log.warning("paypal mailbox not configured; skipping lookup")
            return None

        mail = imaplib.IMAP4_SSL(self._server)
        try:
            mail.login(self._user, self._password)
            mail.select("inbox")

            _, messages = mail.search(None, '(FROM "service@paypal.co.uk")')

            for eid in reversed(messages[0].split()):
                _, msg_data = mail.fetch(eid, "(RFC822)")
                msg = email.message_from_bytes(msg_data[0][1])

                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        if part.get_content_type() in ("text/plain", "text/html"):
                            body = part.get_payload(decode=True).decode(errors="ignore")
                            break
                else:
                    body = msg.get_payload(decode=True).decode(errors="ignore")

                if paypal_tx_id not in body:
                    continue

                match = _AMOUNT_RE.search(body)
                if match:
                    return float(match.group(1).replace(",", "."))

            return None
        finally:
            # The original opened a socket per call and never closed it; a
            # burst of verifies would exhaust the mailbox's connection limit.
            try:
                mail.logout()
            except Exception:  # noqa: BLE001 - teardown must not mask errors
                pass
