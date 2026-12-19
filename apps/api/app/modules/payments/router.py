"""Payment endpoints: /api/website/payments/*"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException

from app.container import PaymentContainer, get_payments
from app.core.concurrency import run_blocking
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.integrations.errors import GiftCardShortfallError, PaymentVerificationError
from app.modules.payments.schemas import (
    USDTToLTCIn,
    USDTToLTCOut,
    VerifyPaymentIn,
    VerifyPaymentOut,
)
from app.modules.payments.service import (
    public_verify_error_message,
    verify_payment_and_generate_key,
)

log = get_logger(__name__)

router = APIRouter(prefix="/payments", tags=["payments"])


@router.post("/USDTtoLTC", response_model=USDTToLTCOut)
async def convert_usdt_to_ltc(
    body: USDTToLTCIn,
    payments: PaymentContainer = Depends(get_payments),
) -> USDTToLTCOut:
    """Convert a USDT amount to the LTC amount to send, at the current rate."""
    try:
        ltc_amount = await run_blocking(payments.binance.ltc_for_usdt, body.amount)
        return USDTToLTCOut(usdt_amount=body.amount, ltc_amount=ltc_amount)
    except Exception as e:  # noqa: BLE001
        log.error("usdt->ltc conversion failed", extra={"extra": {"error": str(e)}})
        raise HTTPException(500, f"Conversion error: {str(e)}")


@router.post("/verify", response_model=VerifyPaymentOut)
async def verify_payment_endpoint(
    body: VerifyPaymentIn,
    payments: PaymentContainer = Depends(get_payments),
    settings: Settings = Depends(get_settings),
) -> VerifyPaymentOut:
    """Verify a payment and issue or extend a license.

    Every failure path is reported to the caller through
    public_verify_error_message: the specific reason goes to the log, not to
    the response, so this endpoint cannot be used to probe which references
    exist.
    """
    context = {
        "order_id": body.order_id,
        "tx_id": body.tx_id,
        "redeem_code": body.redeem_code,
        "redeem_codes": body.redeem_codes,
        "coin": body.coin,
    }
    try:
        async with payments.verify_semaphore:
            result = await asyncio.wait_for(
                verify_payment_and_generate_key(
                    payments,
                    order_id=body.order_id,
                    tx_id=body.tx_id,
                    redeem_code=body.redeem_code,
                    redeem_codes=body.redeem_codes,
                    coin=body.coin,
                    existing_username=body.existing_username,
                ),
                timeout=settings.verify_timeout_seconds,
            )
        return VerifyPaymentOut(**result)

    except TimeoutError:
        log.error("verification timeout", extra={"extra": context})
        raise HTTPException(504, public_verify_error_message(504))

    except GiftCardShortfallError as e:
        # The buyer's own money was taken, so tell them how much and what to
        # do. Nothing here reveals anything about other people's references.
        log.error(
            "gift cards redeemed without fulfilment", extra={"extra": {**context, "redeemed": str(e.redeemed_total)}}
        )
        raise HTTPException(
            400,
            f"Your gift cards (worth {e.redeemed_total} USDT) were redeemed but your access "
            "could not be completed. Contact support on Discord with your gift card codes.",
        )

    except HTTPException as e:
        log.warning(
            "verification rejected",
            extra={"extra": {**context, "status": e.status_code, "detail": str(e.detail)}},
        )
        raise HTTPException(e.status_code, public_verify_error_message(e.status_code))

    except PaymentVerificationError as e:
        log.warning(
            "payment provider rejected",
            extra={"extra": {**context, "status": e.status_code, "detail": e.detail}},
        )
        raise HTTPException(e.status_code, public_verify_error_message(e.status_code))

    except Exception as e:  # noqa: BLE001
        log.error("verification failed", extra={"extra": {**context, "error": str(e)}})
        raise HTTPException(500, "Internal verification error")
