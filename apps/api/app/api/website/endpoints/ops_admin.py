"""Operator endpoints under /api/website/admin, for the site admin.

Authenticated with the admin session cookie issued at /api/admin/auth/login.

Both old paths are still served — the site's admin view and legacy scripts may
call them.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import PaymentContainer, get_payments
from app.core.admin_auth import require_admin
from app.core.concurrency import run_blocking
from app.core.logging import get_logger
from app.schemas.payments import AddManualTransactionIn

log = get_logger(__name__)

router = APIRouter(
    prefix="/admin",
    tags=["website-admin"],
    dependencies=[Depends(require_admin)],
)


@router.get("/verified_payments")
async def admin_verified_payments(
    payments: PaymentContainer = Depends(get_payments),
) -> dict:
    try:
        rows = await run_blocking(payments.db.fetch_all_verified_payments)
        return {"verified_payments": rows}
    except Exception:  # noqa: BLE001
        log.exception("failed to fetch verified payments")
        raise HTTPException(500, "Failed to fetch verified payments")


@router.post("/verified_payments")
async def admin_add_manual_transaction(
    body: AddManualTransactionIn,
    payments: PaymentContainer = Depends(get_payments),
) -> dict:
    """Record a payment that was settled outside the automated flow."""
    try:
        existing = await run_blocking(payments.db.fetch_all_verified_payments)
        if any(p.get("transaction_id") == body.transaction_id for p in existing):
            raise HTTPException(400, f"Transaction {body.transaction_id} already exists")

        await run_blocking(
            payments.db.add_manual_transaction,
            body.transaction_id,
            str(body.amount),
            body.coin,
            body.network,
            body.key,
        )

        await payments.notifier.key_delivered(
            key=body.key or "[Manual Entry]",
            amount=int(body.amount),
            plan_days=0,
            coin=body.coin,
            network=body.network,
            transaction_id=body.transaction_id,
            source="Manual Admin Entry",
            message="Transaction manually added by admin",
        )

        return {
            "status": "success",
            "message": f"Transaction {body.transaction_id} added successfully",
            "transaction_id": body.transaction_id,
            "amount": body.amount,
            "coin": body.coin,
            "network": body.network,
            "key": body.key,
        }

    except ValueError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("failed to add manual transaction")
        raise HTTPException(500, f"Failed to add transaction: {str(e)}")
