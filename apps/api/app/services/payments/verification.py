"""The verify-and-issue-a-license flow.

Moved from main.py with its control flow intact. This is the function that
mints licenses and marks payments consumed, so the ordering here is
deliberate and load-bearing:

* An existing username is validated with the provider FIRST, so a typo cannot
  consume a payment that then has nowhere to go.
* The already-verified check runs before verification for every method, so a
  replayed reference is rejected rather than double-issued.
* The payment is recorded before the delivery notification is sent — a failed
  webhook must not lose a license that was already issued.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any, Optional

from fastapi import HTTPException

from app.core.concurrency import run_blocking
from app.core.logging import get_logger
from app.schemas.payments import MAX_GIFT_CARDS
from app.services.payments.errors import GiftCardShortfallError
from app.services.payments.keyauth import KeyAuthRequestError
from app.services.payments.plans import active_days_map, adjust_amount

log = get_logger(__name__)


def normalize_optional_token(
    value: Optional[str], *, field_name: str, max_len: int
) -> Optional[str]:
    if value is None:
        return None
    v = value.strip()
    if not v:
        return None
    if len(v) > max_len:
        raise HTTPException(400, f"{field_name} is too long")
    return v


def public_verify_error_message(status_code: int) -> str:
    """Caller-facing text for a failed verify.

    Deliberately vague: the detailed reason goes to the log, not to a public
    endpoint where it would help someone probe which references exist.
    """
    if status_code == 400:
        return "Unable to verify this payment. Please check your details and try again."
    if status_code == 404:
        return "The username was not found. Please check and try again."
    if status_code == 409:
        return "This payment has already been used."
    if status_code == 429:
        return "Too many requests. Please wait and try again."
    if status_code in (502, 503):
        return "Service is temporarily unavailable. Please try again shortly."
    if status_code == 504:
        return "Verification is taking longer than expected. Please try again."
    return "Unable to process your request right now."


async def _record_unfulfilled(payments, redeemed: list[tuple[str, Decimal]]) -> Decimal:
    """Gift cards were redeemed but no license was issued.

    Redemption cannot be undone, so the cards are written to verified_payments
    (a replay then 409s and the dashboard shows the money) and the operator is
    alerted to resolve it by hand. Every step is best-effort: this runs on an
    error path and must not mask the original failure.
    """
    taken = [(code, raw) for code, raw in redeemed if raw > 0]
    total = sum((raw for _, raw in taken), Decimal("0"))
    for code, raw in taken:
        try:
            await run_blocking(
                payments.db.mark_payment_verified,
                code, str(raw), "GIFT", "", "REDEEM_UNFULFILLED", None, code,
            )
        except Exception:  # noqa: BLE001
            log.exception("failed to record unfulfilled gift card")
    try:
        await payments.notifier.send_embed(
            title="Gift Cards Redeemed - Not Fulfilled",
            description="Gift cards were redeemed but no license was issued. Resolve manually.",
            fields=[
                {"name": "Redeemed total (USDT)", "value": str(total), "inline": True},
                {"name": "Codes", "value": "\n".join(f"{c}: {r}" for c, r in taken) or "-", "inline": False},
            ],
            color=0xFF5555,
        )
    except Exception:  # noqa: BLE001
        log.exception("unfulfilled gift card alert failed")
    return total


async def verify_payment_and_generate_key(
    payments,
    *,
    order_id: Optional[str] = None,
    tx_id: Optional[str] = None,
    redeem_code: Optional[str] = None,
    redeem_codes: Optional[list[str]] = None,
    coin: Optional[str] = None,
    existing_username: Optional[str] = None,
) -> dict[str, Any]:
    """`payments` is the PaymentContainer holding db / binance / keyauth."""
    db = payments.db
    binance = payments.binance
    keyauth = payments.keyauth

    order_id = normalize_optional_token(order_id, field_name="order_id", max_len=128)
    tx_id = normalize_optional_token(tx_id, field_name="tx_id", max_len=128)
    gift_codes: list[str] = []
    # The request schema folds `redeem_code` into `redeem_codes`; only add the
    # single code when the list does not already carry it.
    single = [redeem_code] if redeem_code and redeem_code not in (redeem_codes or []) else []
    for raw_code in [*single, *(redeem_codes or [])]:
        code = normalize_optional_token(raw_code, field_name="redeem_code", max_len=128)
        if code:
            gift_codes.append(code)
    if len(gift_codes) > MAX_GIFT_CARDS:
        raise HTTPException(400, f"At most {MAX_GIFT_CARDS} gift cards per payment")
    if len(set(gift_codes)) != len(gift_codes):
        raise HTTPException(400, "Duplicate gift card code")
    redeem_code = gift_codes[0] if gift_codes else None
    coin = normalize_optional_token(coin, field_name="coin", max_len=10)
    existing_username = normalize_optional_token(
        existing_username, field_name="existing_username", max_len=128
    )
    coin = coin.upper() if coin else None

    # Validate the username before touching the payment, so a wrong one never
    # consumes it.
    if existing_username:
        try:
            verify_result = await run_blocking(keyauth.verify_user, existing_username)
        except KeyAuthRequestError as e:
            if e.status_code in (400, 404, 406):
                raise HTTPException(404, f"Username verification failed: {e.detail}")
            raise HTTPException(502, f"License provider error: {e.detail}")
        except Exception as e:  # noqa: BLE001
            log.exception("keyauth user verification failed")
            raise HTTPException(502, f"License provider error: {str(e)}")

        if verify_result.get("success") is not True:
            detail = (
                verify_result.get("message")
                or verify_result.get("msg")
                or "User not found on KeyAuth server"
            )
            raise HTTPException(404, f"Username verification failed: {detail}")

    amount = 0
    redeemed: list[tuple[str, Decimal]] = []
    matched_tx = None
    asset = None
    reference_id = None
    is_order_ref = False

    # 1. Binance Pay order
    if order_id:
        if await run_blocking(db.is_payment_verified, order_id):
            raise HTTPException(409, "Order already verified")

        amount = await run_blocking(binance.verify_payment_with_order_id, order_id)
        matched_tx = order_id
        asset = "USDT"
        reference_id = order_id
        is_order_ref = True

    # 2. Gift card(s)
    elif gift_codes:
        # Every replay check runs before the first redeem: redeeming is
        # irreversible, so one used code must not cost the buyer the others.
        for code in gift_codes:
            if await run_blocking(db.is_payment_verified, code):
                raise HTTPException(409, "Redeem already used")

        try:
            for code in gift_codes:
                raw = await run_blocking(binance.redeem_amount, code)
                redeemed.append((code, raw))
        except (Exception, asyncio.CancelledError) as e:
            if any(raw > 0 for _, raw in redeemed):
                redeemed_total = await _record_unfulfilled(payments, redeemed)
                if isinstance(e, asyncio.CancelledError):
                    raise
                log.warning("gift card redeem failed after earlier cards were taken")
                raise GiftCardShortfallError(redeemed_total) from None
            raise

        amount = adjust_amount(sum((raw for _, raw in redeemed), Decimal("0")))
        matched_tx = redeem_code
        asset = "GIFT"
        reference_id = redeem_code

    # 3. Crypto deposit
    else:
        coin = coin or "USDT"
        if coin not in ("USDT", "LTC"):
            raise HTTPException(400, "Coin must be USDT or LTC")

        if tx_id:
            if await run_blocking(db.is_payment_verified, tx_id):
                raise HTTPException(409, "Transaction already verified")

            amount = await run_blocking(binance.verify_payment, tx_id, coin)
            matched_tx = tx_id
        else:
            amount, matched_tx = await run_blocking(binance.verify_payment_by_coin, coin)

            if not matched_tx:
                raise HTTPException(400, "No valid transaction found")

            if await run_blocking(db.is_payment_verified, matched_tx):
                raise HTTPException(409, "Transaction already verified")

        asset = coin
        reference_id = matched_tx

    try:
        if amount <= 0:
            raise HTTPException(400, "Payment not verified")

        amount = int(amount)

        days_map = active_days_map()
        if amount not in days_map:
            raise HTTPException(400, f"Invalid payment amount: {amount}")

        plan_days = days_map[amount]

        message = None
        key: Optional[str] = None
        verification_artifact = ""

        if existing_username:
            try:
                extend_result = await run_blocking(
                    keyauth.extend_user, existing_username, plan_days
                )
            except Exception as e:  # noqa: BLE001
                log.exception("keyauth extend failed")
                raise HTTPException(502, f"License provider error: {str(e)}")

            if extend_result.get("success") is not True:
                raise HTTPException(502, extend_result.get("message") or "Failed to extend user")

            message = extend_result.get("message") or "Successfully extended user(s)!"
            verification_artifact = existing_username
        else:
            try:
                key = await run_blocking(keyauth.generate_key, plan_days)
            except Exception:  # noqa: BLE001
                log.exception("keygen failed")
                raise HTTPException(502, "License provider error")

            verification_artifact = key
    except (Exception, asyncio.CancelledError) as e:
        # Cards already redeemed but no license issued (short total, provider
        # outage, timeout): nothing can be refunded, so record and alert.
        if any(raw > 0 for _, raw in redeemed):
            redeemed_total = await _record_unfulfilled(payments, redeemed)
            if isinstance(e, asyncio.CancelledError):
                raise
            raise GiftCardShortfallError(redeemed_total) from None
        raise

    network = (
        "BINANCE_PAY" if order_id
        else "REDEEM" if gift_codes
        else "KEYAUTH_EXTEND" if existing_username
        else ("LTC" if coin == "LTC" else "TRX")
    )

    # Recorded before the notification: a webhook failure must not lose a
    # license that has already been issued. A multi-card payment writes one
    # row per code so each is marked used; the first carries the tier amount
    # and the rest carry 0, keeping revenue and plan mapping correct.
    if gift_codes:
        for index, code in enumerate(gift_codes):
            await run_blocking(
                db.mark_payment_verified,
                code,
                str(amount) if index == 0 else "0",
                asset,
                verification_artifact,
                network,
                None,
                code,
            )
    else:
        await run_blocking(
            db.mark_payment_verified,
            reference_id,
            str(amount),
            asset,
            verification_artifact,
            network,
            order_id if is_order_ref else None,
            None if is_order_ref else matched_tx,
        )

    transaction_id_out = None if is_order_ref else matched_tx
    source = (
        "Binance Pay" if order_id
        else "Redeem Code" if gift_codes
        else f"{coin or asset or 'USDT'} Deposit"
    )

    await payments.notifier.key_delivered(
        key=key,
        amount=amount,
        plan_days=plan_days,
        coin=str(asset or coin or "USDT"),
        network=network,
        order_id=order_id if is_order_ref else None,
        transaction_id=None if redeem_code else transaction_id_out,
        redeem_code=", ".join(gift_codes) if gift_codes else None,
        source=source,
        existing_username=existing_username,
        message=message,
    )

    return {
        "status": "success",
        "verified": True,
        "amount": amount,
        "plan_days": plan_days,
        "key": key,
        "message": message,
        "order_id": order_id if is_order_ref else None,
        "transaction_id": transaction_id_out,
        "tx_id": transaction_id_out,
        "redeem_code": None if transaction_id_out else redeem_code,
        "redeem_codes": gift_codes or None,
        "coin": asset,
        "existing_username": existing_username,
    }
