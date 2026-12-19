"""The verify flow's single-use guarantee under concurrency and failure.

The old flow was check -> issue -> record, so two requests carrying the same
payment could both pass the check and both mint a license. The reference is now
claimed (committed `pending`) before the license is issued, and the unique
constraint arbitrates. These tests drive the service function directly so they
can race it.
"""
from __future__ import annotations

import asyncio
import time
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.core.config import get_settings
from app.db.base import Base
from app.db.session import create_engine, create_sessionmaker
from app.integrations.errors import GiftCardShortfallError
from app.modules.payments.service import verify_payment_and_generate_key
from app.tests.conftest import sql
from app.tests.test_payments_api import FakeBinance, FakeKeyAuth, FakeNotifier, FakePayments


class SlowKeyAuth(FakeKeyAuth):
    """generate_key is slow and hands out a distinct key per call, widening the
    race window and making a double-mint visible."""

    def __init__(self, delay=0.15):
        super().__init__()
        self.delay = delay
        self.issued: list[str] = []

    def generate_key(self, expiry_days):
        time.sleep(self.delay)
        key = f"KEY-{len(self.issued) + 1}"
        self.issued.append(key)
        return key


class BrokenKeyAuth(FakeKeyAuth):
    def generate_key(self, expiry_days):
        raise RuntimeError("provider exploded")


@pytest.fixture
async def payments(app_env, db_path):
    engine = create_engine(get_settings())
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    p = FakePayments(binance=FakeBinance(amount=Decimal("6")), keyauth=SlowKeyAuth())
    p.sessionmaker = create_sessionmaker(engine)  # shadow the lazy property
    p.notifier = FakeNotifier()
    yield p
    await engine.dispose()


def _rows(db_path):
    return sql(db_path, "SELECT reference_id, status, key FROM verified_payments ORDER BY id")


class _P:
    """FakePayments exposes sessionmaker as a read-only property; use a plain
    holder so the async fixture can point it at its own engine."""

    def __init__(self, base, sm):
        self.__dict__.update(base.__dict__)
        self.sessionmaker = sm


@pytest.fixture
async def svc(app_env, db_path):
    engine = create_engine(get_settings())
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = create_sessionmaker(engine)

    def build(**overrides):
        return _P(FakePayments(**overrides), sm)

    yield build
    await engine.dispose()


async def test_concurrent_requests_for_one_payment_mint_exactly_one_key(svc, db_path):
    keyauth = SlowKeyAuth()
    p = svc(binance=FakeBinance(amount=Decimal("6")), keyauth=keyauth)

    results = await asyncio.gather(
        *(verify_payment_and_generate_key(p, tx_id="tx-race", coin="USDT") for _ in range(5)),
        return_exceptions=True,
    )

    ok = [r for r in results if isinstance(r, dict)]
    rejected = [r for r in results if isinstance(r, HTTPException)]
    assert len(ok) == 1, results
    assert all(r.status_code == 409 for r in rejected) and len(rejected) == 4
    assert keyauth.issued == ["KEY-1"], "a license was minted for a payment that was already claimed"
    assert _rows(db_path) == [("tx-race", "completed", "KEY-1")]


async def test_a_provider_failure_releases_the_claim_so_the_buyer_can_retry(svc, db_path):
    p = svc(binance=FakeBinance(amount=Decimal("6")), keyauth=BrokenKeyAuth())
    with pytest.raises(HTTPException) as exc:
        await verify_payment_and_generate_key(p, tx_id="tx-retry", coin="USDT")
    assert exc.value.status_code == 502
    assert _rows(db_path) == [], "a failed issuance left the payment burned"

    p2 = svc(binance=FakeBinance(amount=Decimal("6")), keyauth=FakeKeyAuth(key="GOOD"))
    result = await verify_payment_and_generate_key(p2, tx_id="tx-retry", coin="USDT")
    assert result["key"] == "GOOD"


async def test_a_timeout_leaves_the_claim_pending_rather_than_releasing_it(svc, db_path):
    """The provider call may still finish in its thread after the request is
    cancelled, so freeing the reference could let it mint twice. Fail closed."""
    p = svc(binance=FakeBinance(amount=Decimal("6")), keyauth=SlowKeyAuth(delay=0.6))

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            verify_payment_and_generate_key(p, tx_id="tx-slow", coin="USDT"), timeout=0.2
        )

    assert _rows(db_path) == [("tx-slow", "pending", "")]
    # ... and a replay is refused while it is pending.
    with pytest.raises(HTTPException) as exc:
        await verify_payment_and_generate_key(
            svc(binance=FakeBinance(amount=Decimal("6"))), tx_id="tx-slow", coin="USDT"
        )
    assert exc.value.status_code == 409


async def test_an_unfinalised_claim_still_returns_the_key_to_the_buyer(svc, db_path, monkeypatch):
    """If the DB blips after the license exists, the buyer must still get it."""
    from app.modules.payments import repo

    async def boom(*a, **k):
        raise RuntimeError("db down")

    real_sleep = asyncio.sleep

    async def no_wait(_seconds):
        await real_sleep(0)

    monkeypatch.setattr(repo, "finalize", boom)
    monkeypatch.setattr("app.modules.payments.service.asyncio.sleep", no_wait)
    p = svc(binance=FakeBinance(amount=Decimal("6")), keyauth=FakeKeyAuth(key="PAID-KEY"))

    result = await verify_payment_and_generate_key(p, tx_id="tx-blip", coin="USDT")

    assert result["key"] == "PAID-KEY"
    assert _rows(db_path) == [("tx-blip", "pending", "")]  # visible to an operator


async def test_gift_card_shortfall_after_claim_is_recorded_as_unfulfilled(svc, db_path):
    p = svc(binance=FakeBinance(amounts={"a": Decimal("0.3"), "b": Decimal("0.4")}))
    with pytest.raises(GiftCardShortfallError):
        await verify_payment_and_generate_key(p, redeem_codes=["a", "b"])
    assert [(r[0], r[1]) for r in _rows(db_path)] == [("a", "completed"), ("b", "completed")]
