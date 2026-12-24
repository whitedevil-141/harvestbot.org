"""The verify-and-issue-a-license flow.

Moved from main.py with its control flow intact. This is the function that
mints licenses and marks payments consumed, so the ordering here is
deliberate and load-bearing:

* An existing username is validated with the provider FIRST, so a typo cannot
  consume a payment that then has nowhere to go.
* The already-verified check runs before verification for every method, so a
  replayed reference is rejected rather than double-issued.
* The reference is CLAIMED (committed as `pending`) after the payment is
  verified and BEFORE the license is issued. The unique constraint on the
  reference makes that claim race-free, so two concurrent requests for one
  payment cannot both mint a key. The claim is released only on a definite
  failure; on a timeout/cancellation it is left pending -- fail closed -- since
  the provider call may still complete in its thread, and a pending row shows
  up in the dashboard for an operator to resolve.
* The payment is finalised before the delivery notification is sent — a failed
  webhook must not lose a license that was already issued.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

from fastapi import HTTPException

from app.core.concurrency import run_blocking
from app.core.logging import get_logger
from app.integrations.errors import GiftCardShortfallError
from app.integrations.keyauth import KeyAuthRequestError
from app.integrations.notifications import spawn
from app.modules.payments import repo
from app.modules.payments.plans import active_days_map, adjust_amount
from app.modules.payments.schemas import MAX_GIFT_CARDS
from app.modules.resellers.attribution import find_referrer, record_sale
from app.modules.settings.service import sync_pricing_mode

log = get_logger(__name__)


def normalize_optional_token(value: str | None, *, field_name: str, max_len: int) -> str | None:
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
            await repo.record_unfulfilled(payments.sessionmaker, code, raw)
        except Exception:  # noqa: BLE001
            log.exception("failed to record unfulfilled gift card")
    # Any claim for a card that was NOT actually taken has nothing to protect.
    untaken = [code for code, raw in redeemed if raw <= 0]
    if untaken:
        try:
            await repo.release(payments.sessionmaker, untaken)
        except Exception:  # noqa: BLE001
            log.exception("failed to release untaken gift card claims")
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
    order_id: str | None = None,
    tx_id: str | None = None,
    redeem_code: str | None = None,
    redeem_codes: list[str] | None = None,
    coin: str | None = None,
    existing_username: str | None = None,
    discord_id: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """`payments` is the PaymentContainer holding sessionmaker / binance / keyauth.

    `discord_id` and `ref` only decide which reseller, if any, earns a
    commission. They are the caller's claim and never affect the purchase.
    """
    sm = payments.sessionmaker
    binance = payments.binance
    keyauth = payments.keyauth

    # Price lists are decided before any amount is matched, so pick up a mode
    # change made in the dashboard (possibly via another instance) first.
    await sync_pricing_mode(sm)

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
    existing_username = normalize_optional_token(existing_username, field_name="existing_username", max_len=128)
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
            detail = verify_result.get("message") or verify_result.get("msg") or "User not found on KeyAuth server"
            raise HTTPException(404, f"Username verification failed: {detail}")

    # Before the payment: once it completes, a first-time buyer is on record as
    # an existing customer, whom no reseller can claim.
    referrer = await find_referrer(payments, discord_id, ref)

    amount = 0
    redeemed: list[tuple[str, Decimal]] = []
    matched_tx = None
    asset = None
    reference_id = None
    is_order_ref = False

    # 1. Binance Pay order
    if order_id:
        if await repo.exists(sm, order_id):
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
            if await repo.exists(sm, code):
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
            if await repo.exists(sm, tx_id):
                raise HTTPException(409, "Transaction already verified")

            amount = await run_blocking(binance.verify_payment, tx_id, coin)
            matched_tx = tx_id
        else:
            amount, matched_tx = await run_blocking(binance.verify_payment_by_coin, coin)

            if not matched_tx:
                raise HTTPException(400, "No valid transaction found")

            if await repo.exists(sm, matched_tx):
                raise HTTPException(409, "Transaction already verified")

        asset = coin
        reference_id = matched_tx

    network = (
        "BINANCE_PAY"
        if order_id
        else "REDEEM"
        if gift_codes
        else "KEYAUTH_EXTEND"
        if existing_username
        else ("LTC" if coin == "LTC" else "TRX")
    )

    claimed: list[str] = []
    try:
        if amount <= 0:
            raise HTTPException(400, "Payment not verified")

        amount = int(amount)

        days_map = active_days_map()
        if amount not in days_map:
            raise HTTPException(400, f"Invalid payment amount: {amount}")

        plan_days = days_map[amount]

        # Claim the reference(s) now, before anything irreversible. A multi-card
        # payment writes one row per code so each is marked used; the first
        # carries the tier amount and the rest carry 0, keeping revenue and plan
        # mapping correct.
        if gift_codes:
            claims = [
                repo.Claim(
                    reference_id=code,
                    amount=Decimal(amount) if index == 0 else Decimal(0),
                    coin=asset,
                    network=network,
                    transaction_id=code,
                )
                for index, code in enumerate(gift_codes)
            ]
        else:
            claims = [
                repo.Claim(
                    reference_id=reference_id,
                    amount=Decimal(amount),
                    coin=asset,
                    network=network,
                    order_id=order_id if is_order_ref else None,
                    transaction_id=None if is_order_ref else matched_tx,
                )
            ]
        if not await repo.claim(sm, claims):
            raise HTTPException(409, "Payment already used")
        claimed = [c.reference_id for c in claims]

        message = None
        key: str | None = None
        verification_artifact = ""

        if existing_username:
            try:
                extend_result = await run_blocking(keyauth.extend_user, existing_username, plan_days)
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
    except asyncio.CancelledError:
        # Timed out / client gone. The provider call may still finish in its
        # thread, so a claim is NOT released: it stays `pending` (reference
        # burned, fail closed) for an operator to resolve. Gift cards already
        # taken are recorded as unfulfilled.
        if any(raw > 0 for _, raw in redeemed):
            await _record_unfulfilled(payments, redeemed)
        raise
    except Exception:  # noqa: BLE001
        # Cards already redeemed but no license issued (short total, provider
        # outage): nothing can be refunded, so record and alert.
        if any(raw > 0 for _, raw in redeemed):
            redeemed_total = await _record_unfulfilled(payments, redeemed)
            raise GiftCardShortfallError(redeemed_total) from None
        # A definite failure before any license was issued: free the claim so
        # the buyer can retry.
        if claimed:
            try:
                await repo.release(sm, claimed)
            except Exception:  # noqa: BLE001
                log.exception("failed to release payment claim", extra={"extra": {"refs": claimed}})
        raise

    # The license now exists. Finalise the claim; if the database blips here the
    # buyer must still get what they paid for, so retry and then fall back to
    # logging the key for manual reconciliation rather than failing the request.
    for attempt in range(3):
        try:
            await repo.finalize(sm, claimed, verification_artifact)
            break
        except Exception:  # noqa: BLE001
            log.exception("failed to finalise payment", extra={"extra": {"attempt": attempt + 1}})
            await asyncio.sleep(0.2 * (attempt + 1))
    else:
        log.critical(
            "payment left pending after license issued; reconcile manually",
            extra={"extra": {"refs": claimed, "license": verification_artifact, "amount": amount}},
        )
        # The server log is not where an operator is looking. This needs a human.
        try:
            await payments.notifier.send_embed(
                title="Payment Needs Manual Reconciliation",
                description=(
                    "A license was issued but the payment could not be marked complete. "
                    "The buyer has their key. Find the row in the dashboard (status Pending) "
                    "and confirm it by hand."
                ),
                fields=[
                    {"name": "Reference(s)", "value": ", ".join(f"`{c}`" for c in claimed) or "-", "inline": False},
                    {"name": "Amount (USDT)", "value": str(amount), "inline": True},
                ],
                color=0xFF5555,
            )
        except Exception:  # noqa: BLE001
            log.exception("reconciliation alert failed")

    # In the background: the buyer must not wait for this, and a request that
    # times out from here on must not take the reseller's commission with it.
    # The first claim is the row that carries the amount.
    if referrer is not None:
        spawn(record_sale(payments, referrer, claimed[0]))

    transaction_id_out = None if is_order_ref else matched_tx
    source = "Binance Pay" if order_id else "Redeem Code" if gift_codes else f"{coin or asset or 'USDT'} Deposit"

    try:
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
    except Exception:  # noqa: BLE001
        # Never fail a completed purchase over the notification.
        log.exception("delivery notification failed")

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
