"""Transaction management: query, manual add, void/restore, export, overview.

Nothing here ever DELETEs a payment row. "Removing" a transaction voids it,
because the row's unique `reference_id` is what stops the same Binance deposit
or gift card from being redeemed for a second license; deleting the row would
silently re-open that door.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import aware, utcnow
from app.db.models import (
    SOURCE_MANUAL,
    STATUS_COMPLETED,
    STATUS_VOIDED,
    AdminUser,
    VerifiedPayment,
)
from app.modules.audit import service as audit
from app.modules.auth.deps import AdminContext
from app.modules.payments.plans import PLAN_ORDER, plan_label
from app.modules.transactions.methods import canonical_method
from app.modules.transactions.schemas import (
    Breakdown,
    ManualTransactionIn,
    OverviewOut,
    OverviewTotals,
    SeriesPoint,
    TopPlan,
    TransactionOut,
)

EXPORT_LIMIT = 50_000
SORTABLE = {
    "verified_at": VerifiedPayment.verified_at,
    "amount": VerifiedPayment.amount,
    "coin": VerifiedPayment.coin,
    "network": VerifiedPayment.network,
    "status": VerifiedPayment.status,
}


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


@dataclass
class TxFilter:
    q: str | None = None
    status: str = "active"
    coin: str | None = None
    network: str | None = None
    source: str | None = None
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    date_from: date | None = None
    date_to: date | None = None

    def as_dict(self) -> dict:
        return {k: (str(v) if v is not None else None) for k, v in self.__dict__.items() if v not in (None, "")}


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _where(f: TxFilter) -> list:
    clauses = []
    if f.status == "active":
        clauses.append(VerifiedPayment.status != STATUS_VOIDED)
    elif f.status != "all":
        clauses.append(VerifiedPayment.status == f.status)
    if f.q and f.q.strip():
        pattern = f"%{_like_escape(f.q.strip())}%"
        clauses.append(
            or_(
                *(
                    col.ilike(pattern, escape="\\")
                    for col in (
                        VerifiedPayment.reference_id,
                        VerifiedPayment.transaction_id,
                        VerifiedPayment.order_id,
                        VerifiedPayment.key,
                        VerifiedPayment.note,
                        VerifiedPayment.network,
                    )
                )
            )
        )
    if f.coin:
        clauses.append(VerifiedPayment.coin == f.coin.upper())
    if f.network:
        clauses.append(VerifiedPayment.network == f.network)
    if f.source:
        clauses.append(VerifiedPayment.source == f.source)
    if f.min_amount is not None:
        clauses.append(VerifiedPayment.amount >= f.min_amount)
    if f.max_amount is not None:
        clauses.append(VerifiedPayment.amount <= f.max_amount)
    if f.date_from:
        clauses.append(VerifiedPayment.verified_at >= datetime.combine(f.date_from, time.min, timezone.utc))
    if f.date_to:
        clauses.append(
            VerifiedPayment.verified_at < datetime.combine(f.date_to + timedelta(days=1), time.min, timezone.utc)
        )
    return clauses


async def actor_emails(db: AsyncSession, rows: list[VerifiedPayment]) -> dict[str, str]:
    """admin id -> email for everyone named on these rows, in one query.

    created_by / voided_by store the admin's id (the column is 36 chars and must
    survive an email change). The dashboard wants a person, not a UUID.
    """
    ids = {x for r in rows for x in (r.created_by, r.voided_by) if x}
    if not ids:
        return {}
    found = await db.execute(select(AdminUser.id, AdminUser.email).where(AdminUser.id.in_(ids)))
    return {admin_id: email for admin_id, email in found.all()}


async def out(db: AsyncSession, row: VerifiedPayment) -> TransactionOut:
    return to_out(row, await actor_emails(db, [row]))


def to_out(row: VerifiedPayment, actors: dict[str, str] | None = None) -> TransactionOut:
    actors = actors or {}
    return TransactionOut(
        id=row.id,
        reference_id=row.reference_id,
        order_id=row.order_id,
        transaction_id=row.transaction_id,
        amount=float(row.amount),
        coin=row.coin,
        network=row.network,
        key=row.key or "",
        verified_at=aware(row.verified_at),
        status=row.status,
        source=row.source,
        note=row.note,
        created_by=actors.get(row.created_by, row.created_by) if row.created_by else None,
        voided_at=aware(row.voided_at),
        voided_by=actors.get(row.voided_by, row.voided_by) if row.voided_by else None,
        void_reason=row.void_reason,
        plan=plan_label(row.amount) if row.amount else None,
    )


def _snapshot(row: VerifiedPayment) -> dict:
    return to_out(row).model_dump(mode="json")


async def list_transactions(
    db: AsyncSession, f: TxFilter, *, page: int, page_size: int, sort: str, direction: str
) -> tuple[list[VerifiedPayment], int, int, Decimal]:
    where = _where(f)
    total = (await db.execute(select(func.count()).select_from(VerifiedPayment).where(*where))).scalar_one()

    # Revenue only ever counts completed payments, whatever the status filter.
    rev_count, revenue = (
        await db.execute(
            select(func.count(), func.coalesce(func.sum(VerifiedPayment.amount), 0)).where(
                *_where_without_status(f), VerifiedPayment.status == STATUS_COMPLETED
            )
        )
    ).one()

    col = SORTABLE.get(sort, VerifiedPayment.verified_at)
    order = col.asc() if direction == "asc" else col.desc()
    rows = (
        (
            await db.execute(
                select(VerifiedPayment)
                .where(*where)
                .order_by(order, VerifiedPayment.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    return list(rows), total, rev_count, Decimal(revenue)


def _where_without_status(f: TxFilter) -> list:
    copy = TxFilter(**{**f.__dict__, "status": "all"})
    return _where(copy)


async def get_transaction(db: AsyncSession, tx_id: int) -> VerifiedPayment:
    row = await db.get(VerifiedPayment, tx_id)
    if row is None:
        raise NotFound(f"Transaction {tx_id} not found")
    return row


async def add_manual(db: AsyncSession, ctx: AdminContext, body: ManualTransactionIn) -> VerifiedPayment:
    row = VerifiedPayment(
        reference_id=body.reference_id,
        transaction_id=body.reference_id,
        amount=body.amount,
        coin=body.coin,
        network=body.network,
        key=(body.key or "").strip(),
        verified_at=utcnow(),
        status=STATUS_COMPLETED,
        source=SOURCE_MANUAL,
        note=body.note,
        created_by=ctx.user.id,
    )
    try:
        # A savepoint, so a duplicate rolls back only this insert and the
        # unique index -- not a prior read -- is what decides who wins a race.
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        await db.rollback()
        raise Conflict(
            f"A transaction with reference '{body.reference_id}' already exists "
            "(it may have been removed; removed references stay reserved)."
        ) from None

    audit.record(
        db,
        action="transaction.manual_add",
        actor_id=ctx.user.id,
        actor_email=ctx.user.email,
        entity_type="transaction",
        entity_id=row.id,
        after=_snapshot(row),
        reason=body.note,
        ip=ctx.ip,
    )
    await db.commit()
    return row


async def void(db: AsyncSession, ctx: AdminContext, tx_id: int, reason: str) -> VerifiedPayment:
    row = await get_transaction(db, tx_id)
    if row.status == STATUS_VOIDED:
        raise Conflict("Transaction is already removed")
    before = _snapshot(row)
    row.status = STATUS_VOIDED
    row.voided_at = utcnow()
    row.voided_by = ctx.user.id
    row.void_reason = reason
    audit.record(
        db,
        action="transaction.void",
        actor_id=ctx.user.id,
        actor_email=ctx.user.email,
        entity_type="transaction",
        entity_id=row.id,
        before=before,
        after=_snapshot(row),
        reason=reason,
        ip=ctx.ip,
    )
    await db.commit()
    return row


async def restore(db: AsyncSession, ctx: AdminContext, tx_id: int, reason: str) -> VerifiedPayment:
    row = await get_transaction(db, tx_id)
    if row.status != STATUS_VOIDED:
        raise Conflict("Only removed transactions can be restored")
    before = _snapshot(row)
    row.status = STATUS_COMPLETED
    row.voided_at = None
    row.voided_by = None
    row.void_reason = None
    audit.record(
        db,
        action="transaction.restore",
        actor_id=ctx.user.id,
        actor_email=ctx.user.email,
        entity_type="transaction",
        entity_id=row.id,
        before=before,
        after=_snapshot(row),
        reason=reason,
        ip=ctx.ip,
    )
    await db.commit()
    return row


# ---- export ---------------------------------------------------------------
_CSV_COLUMNS = (
    "id",
    "reference_id",
    "transaction_id",
    "order_id",
    "amount",
    "coin",
    "network",
    "plan",
    "status",
    "source",
    "verified_at",
    "key",
    "note",
    "voided_at",
    "void_reason",
)


def _csv_safe(value: object) -> object:
    """Neutralise spreadsheet formula injection in user-controlled cells."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


async def export_csv(db: AsyncSession, ctx: AdminContext, f: TxFilter, *, sort: str, direction: str) -> tuple[str, int]:
    rows, total, _, _ = await list_transactions(db, f, page=1, page_size=EXPORT_LIMIT, sort=sort, direction=direction)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(_CSV_COLUMNS)
    for row in rows:
        out = to_out(row).model_dump(mode="json")
        writer.writerow([_csv_safe(out.get(col, "")) for col in _CSV_COLUMNS])
    audit.record(
        db,
        action="transactions.export",
        actor_id=ctx.user.id,
        actor_email=ctx.user.email,
        after={"rows": len(rows), "filter": f.as_dict(), "truncated": total > len(rows)},
        ip=ctx.ip,
    )
    await db.commit()
    return buf.getvalue(), len(rows)


# ---- overview -------------------------------------------------------------
def _month_start(d: date) -> date:
    return d.replace(day=1)


def _add_months(d: date, n: int) -> date:
    idx = d.year * 12 + (d.month - 1) + n
    return date(idx // 12, idx % 12 + 1, 1)


async def overview(db: AsyncSession, period: str) -> OverviewOut:
    """Revenue summary over completed payments.

    Aggregated in Python from a narrow column select: portable across Postgres
    and SQLite, and trivially cheap at this table's size. Move to SQL
    date_trunc if it ever reaches the hundreds of thousands.
    """
    today = utcnow().date()
    rows = (
        await db.execute(
            select(
                VerifiedPayment.verified_at,
                VerifiedPayment.amount,
                VerifiedPayment.coin,
                VerifiedPayment.network,
            ).where(VerifiedPayment.status == STATUS_COMPLETED)
        )
    ).all()

    paid = [
        (aware(r.verified_at), Decimal(r.amount), r.coin, canonical_method(r.network))
        for r in rows
        if r.amount and r.amount > 0
    ]

    # Most sold plan across every completed payment. Amounts that match no plan are
    # not a plan, so they cannot win. Ties go to the one that earned more, then to the
    # cheaper plan (PLAN_ORDER).
    plan_sales: dict[str, list] = defaultdict(lambda: [0, Decimal(0)])
    for _, a, *_ in paid:
        label = plan_label(a)
        if label:
            plan_sales[label][0] += 1
            plan_sales[label][1] += a
    top_plan = None
    if plan_sales:
        best = min(
            plan_sales,
            key=lambda k: (-plan_sales[k][0], -plan_sales[k][1], PLAN_ORDER.index(k) if k in PLAN_ORDER else 99),
        )
        top_plan = TopPlan(
            label=best, count=plan_sales[best][0], share_pct=round(plan_sales[best][0] * 100 / len(paid), 1)
        )

    cur_m = _month_start(today)
    prev_m = _add_months(cur_m, -1)
    this_month = sum((a for t, a, *_ in paid if _month_start(t.date()) == cur_m), Decimal(0))
    prev_month = sum((a for t, a, *_ in paid if _month_start(t.date()) == prev_m), Decimal(0))
    revenue = sum((a for _, a, *_ in paid), Decimal(0))

    change = None
    if prev_month > 0:
        change = float(((this_month - prev_month) / prev_month) * 100)

    # Window + bucket granularity for the series and breakdowns.
    if period == "week":
        start, gran = today - timedelta(days=6), "day"
    elif period == "1m":
        start, gran = today - timedelta(days=29), "day"
    elif period == "1yr":
        start, gran = _add_months(cur_m, -11), "month"
    else:  # lifetime
        first = min((t.date() for t, *_ in paid), default=today)
        start, gran = _month_start(first), "month"

    in_window = [(t, a, c, n) for t, a, c, n in paid if t.date() >= start]

    buckets: dict[date, list] = defaultdict(lambda: [Decimal(0), 0])
    for t, a, _, _ in in_window:
        key = t.date() if gran == "day" else _month_start(t.date())
        buckets[key][0] += a
        buckets[key][1] += 1

    series: list[SeriesPoint] = []
    cursor = start
    while cursor <= today:
        rev, cnt = buckets.get(cursor, (Decimal(0), 0))
        series.append(SeriesPoint(bucket=cursor, revenue=float(rev), count=cnt))
        cursor = cursor + timedelta(days=1) if gran == "day" else _add_months(cursor, 1)

    def breakdown(label_of) -> list[Breakdown]:
        acc: dict[str, list] = defaultdict(lambda: [0, Decimal(0)])
        for _, a, c, n in in_window:
            label = label_of(a, c, n)
            acc[label][0] += 1
            acc[label][1] += a
        return [Breakdown(label=k, count=v[0], revenue=float(v[1])) for k, v in acc.items()]

    by_plan = breakdown(lambda a, c, n: plan_label(a) or "Other")
    by_plan.sort(key=lambda b: PLAN_ORDER.index(b.label) if b.label in PLAN_ORDER else 99)

    return OverviewOut(
        period=period,
        granularity=gran,
        totals=OverviewTotals(
            revenue=float(revenue),
            count=len(paid),
            top_plan=top_plan,
            this_month=float(this_month),
            prev_month=float(prev_month),
            month_change_pct=change,
        ),
        by_plan=by_plan,
        by_coin=sorted(breakdown(lambda a, c, n: c), key=lambda b: -b.revenue),
        # Four website methods by revenue; the catch-all always last.
        by_network=sorted(breakdown(lambda a, c, n: n), key=lambda b: (b.label == "OTHER", -b.revenue)),
        series=series,
    )
