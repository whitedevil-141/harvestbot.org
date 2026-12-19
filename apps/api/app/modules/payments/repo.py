"""Persistence for payment references.

Each function runs in its own short transaction on a fresh session. That is
deliberate: a claim must be COMMITTED before the slow, irreversible step (issuing
a license) so a concurrent request for the same reference sees it, and none of
these transactions is ever held open across a call to an external provider.

The UNIQUE constraint on verified_payments.reference_id is the arbiter. There is
no "check, then insert": inserting is the check.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.base import utcnow
from app.db.models import (
    SOURCE_AUTO,
    STATUS_COMPLETED,
    STATUS_PENDING,
    VerifiedPayment,
)

SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class Claim:
    reference_id: str
    amount: Decimal
    coin: str
    network: str | None
    order_id: str | None = None
    transaction_id: str | None = None


async def exists(sm: SessionFactory, reference_id: str) -> bool:
    """True if the reference was ever used -- completed, pending or voided."""
    async with sm() as db:
        return (
            await db.execute(select(VerifiedPayment.id).where(VerifiedPayment.reference_id == reference_id).limit(1))
        ).first() is not None


async def claim(sm: SessionFactory, claims: list[Claim]) -> bool:
    """Reserve every reference atomically (all or none).

    Returns False if any is already taken. Rows start `pending` with no key;
    `finalize` completes them once the license exists.
    """
    async with sm() as db:
        try:
            for c in claims:
                db.add(
                    VerifiedPayment(
                        reference_id=c.reference_id,
                        order_id=c.order_id,
                        transaction_id=c.transaction_id,
                        amount=c.amount,
                        coin=c.coin,
                        network=c.network,
                        key="",
                        status=STATUS_PENDING,
                        source=SOURCE_AUTO,
                        verified_at=utcnow(),
                    )
                )
            await db.commit()
            return True
        except IntegrityError:
            await db.rollback()
            return False


async def finalize(sm: SessionFactory, references: list[str], key: str) -> None:
    """Mark claimed references completed and record the issued key/username."""
    async with sm() as db:
        await db.execute(
            update(VerifiedPayment)
            .where(VerifiedPayment.reference_id.in_(references), VerifiedPayment.status == STATUS_PENDING)
            .values(status=STATUS_COMPLETED, key=key, verified_at=utcnow())
        )
        await db.commit()


async def release(sm: SessionFactory, references: list[str]) -> None:
    """Free claims that never produced a license. Only `pending` rows go; a
    completed or voided reference can never be released."""
    async with sm() as db:
        await db.execute(
            delete(VerifiedPayment).where(
                VerifiedPayment.reference_id.in_(references), VerifiedPayment.status == STATUS_PENDING
            )
        )
        await db.commit()


async def record_unfulfilled(sm: SessionFactory, reference_id: str, amount: Decimal) -> None:
    """A gift card was redeemed (irreversibly) but no license followed.

    Keep the money visible and the code burned: complete the pending claim if
    there is one, otherwise insert the row. Never raises on a duplicate.
    """
    async with sm() as db:
        updated = await db.execute(
            update(VerifiedPayment)
            .where(VerifiedPayment.reference_id == reference_id)
            .values(
                status=STATUS_COMPLETED,
                amount=amount,
                coin="GIFT",
                network="REDEEM_UNFULFILLED",
                key="",
                verified_at=utcnow(),
            )
        )
        if updated.rowcount == 0:
            try:
                db.add(
                    VerifiedPayment(
                        reference_id=reference_id,
                        transaction_id=reference_id,
                        amount=amount,
                        coin="GIFT",
                        network="REDEEM_UNFULFILLED",
                        key="",
                        status=STATUS_COMPLETED,
                        source=SOURCE_AUTO,
                    )
                )
                await db.flush()
            except IntegrityError:
                await db.rollback()
                return
        await db.commit()
