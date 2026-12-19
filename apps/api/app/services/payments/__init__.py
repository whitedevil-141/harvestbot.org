"""Payment gateway services: Binance, KeyAuth, PayPal/IMAP, Discord.

Extracted from the flat payment_service.py / main.py that predated the merge
with the AI support app. The behaviour of the verification paths is unchanged;
what moved is ownership — module-level globals and per-call HTTP clients became
constructor-injected collaborators, so the routes can be tested without
credentials and a request no longer opens a fresh TLS connection.
"""
from __future__ import annotations

from app.services.payments.errors import PaymentVerificationError
from app.services.payments.plans import DAYS_MAP, adjust_amount

__all__ = ["PaymentVerificationError", "DAYS_MAP", "adjust_amount"]
