"""Admin transaction endpoints, mounted at /api/admin."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.db.session import get_session
from app.integrations.notifications import spawn
from app.modules.auth.deps import AdminContext, require_admin
from app.modules.transactions import service
from app.modules.transactions.schemas import (
    ManualTransactionIn,
    OverviewOut,
    SortField,
    StatusFilter,
    TransactionOut,
    TransactionPage,
    TransactionSummary,
    VoidIn,
)

log = get_logger(__name__)

router = APIRouter(tags=["admin:transactions"], dependencies=[Depends(require_admin)])


def _filter(
    q: str | None = Query(None, max_length=200),
    status_: StatusFilter = Query("active", alias="status"),
    coin: str | None = Query(None, max_length=10),
    network: str | None = Query(None, max_length=64),
    source: Literal["auto", "manual"] | None = None,
    min_amount: Decimal | None = Query(None, ge=0),
    max_amount: Decimal | None = Query(None, ge=0),
    date_from: date | None = None,
    date_to: date | None = None,
) -> service.TxFilter:
    return service.TxFilter(
        q=q,
        status=status_,
        coin=coin,
        network=network,
        source=source,
        min_amount=min_amount,
        max_amount=max_amount,
        date_from=date_from,
        date_to=date_to,
    )


def _handle(exc: Exception) -> HTTPException:
    if isinstance(exc, service.NotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


@router.get("/transactions", response_model=TransactionPage)
async def list_transactions(
    f: service.TxFilter = Depends(_filter),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    sort: SortField = "verified_at",
    direction: Literal["asc", "desc"] = Query("desc", alias="dir"),
    db: AsyncSession = Depends(get_session),
) -> TransactionPage:
    rows, total, rev_count, revenue = await service.list_transactions(
        db, f, page=page, page_size=page_size, sort=sort, direction=direction
    )
    actors = await service.actor_emails(db, rows)
    return TransactionPage(
        items=[service.to_out(r, actors) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
        summary=TransactionSummary(count=rev_count, revenue=float(revenue)),
    )


@router.get("/transactions/export.csv")
async def export_transactions(
    f: service.TxFilter = Depends(_filter),
    sort: SortField = "verified_at",
    direction: Literal["asc", "desc"] = Query("desc", alias="dir"),
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> Response:
    body, count = await service.export_csv(db, ctx, f, sort=sort, direction=direction)
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="transactions.csv"',
            "X-Row-Count": str(count),
            "Cache-Control": "no-store",
        },
    )


@router.get("/transactions/{tx_id}", response_model=TransactionOut)
async def get_transaction(tx_id: int, db: AsyncSession = Depends(get_session)) -> TransactionOut:
    try:
        return await service.out(db, await service.get_transaction(db, tx_id))
    except service.NotFound as exc:
        raise _handle(exc)


def _announce(
    request: Request,
    kind: str,
    tx: TransactionOut,
    ctx: AdminContext,
    *,
    reason: str | None = None,
    note: str | None = None,
) -> None:
    """Post the change to Discord without holding the response.

    Fire-and-forget, so a slow or failing webhook neither delays the admin nor
    can undo a change that is already committed.
    """
    notifier = getattr(request.app.state, "notifier", None)
    if notifier is None or not notifier.configured:
        return
    spawn(
        notifier.transaction_event(
            kind,
            reference=tx.reference_id,
            amount=tx.amount,
            coin=tx.coin,
            network=tx.network,
            plan=tx.plan,
            actor=ctx.user.email,
            reason=reason,
            note=note,
        )
    )


@router.post("/transactions", response_model=TransactionOut, status_code=status.HTTP_201_CREATED)
async def add_manual_transaction(
    body: ManualTransactionIn,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> TransactionOut:
    try:
        row = await service.add_manual(db, ctx, body)
    except service.Conflict as exc:
        raise _handle(exc)

    out = await service.out(db, row)
    _announce(request, "added", out, ctx, note=row.note)
    return out


@router.post("/transactions/{tx_id}/void", response_model=TransactionOut)
async def void_transaction(
    tx_id: int,
    body: VoidIn,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> TransactionOut:
    """Remove a transaction. The row is kept (marked voided) and its reference
    stays reserved so the payment cannot be replayed for another license."""
    try:
        out = await service.out(db, await service.void(db, ctx, tx_id, body.reason))
    except (service.NotFound, service.Conflict) as exc:
        raise _handle(exc)
    _announce(request, "removed", out, ctx, reason=body.reason)
    return out


@router.post("/transactions/{tx_id}/restore", response_model=TransactionOut)
async def restore_transaction(
    tx_id: int,
    body: VoidIn,
    request: Request,
    ctx: AdminContext = Depends(require_admin),
    db: AsyncSession = Depends(get_session),
) -> TransactionOut:
    try:
        out = await service.out(db, await service.restore(db, ctx, tx_id, body.reason))
    except (service.NotFound, service.Conflict) as exc:
        raise _handle(exc)
    _announce(request, "restored", out, ctx, reason=body.reason)
    return out


@router.get("/overview", response_model=OverviewOut)
async def overview(
    period: Literal["week", "1m", "1yr", "lifetime"] = "1m",
    db: AsyncSession = Depends(get_session),
) -> OverviewOut:
    return await service.overview(db, period)
