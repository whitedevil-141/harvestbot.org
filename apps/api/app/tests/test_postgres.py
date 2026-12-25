"""Migration and concurrency tests against a REAL Postgres.

Skipped unless TEST_POSTGRES_URL is set (CI provides one; locally, point it at
any throwaway server). SQLite cannot tell us whether the migration is safe on
the live Supabase database or whether the unique constraint really arbitrates a
race, so this is where those two claims are actually checked.

The "production" fixture recreates verified_payments and discord_users with the
exact shape reported by the live database (GENERATED ALWAYS identity, unnamed
check constraint, key NOT NULL with no default), seeds rows, and migrates.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import asyncpg
import pytest

URL = os.environ.get("TEST_POSTGRES_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_POSTGRES_URL not set")

RESELLER_TABLES = {"resellers", "reseller_referrals", "reseller_commissions", "reseller_payouts", "reseller_clicks"}

API_DIR = Path(__file__).resolve().parents[2]

PROD_SHAPE = """
CREATE TABLE verified_payments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reference_id text NOT NULL UNIQUE CHECK (length(TRIM(BOTH FROM reference_id)) > 0),
    order_id text, transaction_id text,
    amount numeric NOT NULL, coin text NOT NULL, network text,
    key text NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE discord_users (
    discord_id text PRIMARY KEY, paid boolean NOT NULL DEFAULT false,
    paid_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(), username text
);
INSERT INTO verified_payments (reference_id, transaction_id, amount, coin, network, key, verified_at) VALUES
    ('tx-1', 'tx-1', 6, 'USDT', 'TRX', 'KEY-A', '2026-11-01T10:00:00Z'),
    ('order-2', NULL, 25, 'USDT', 'BINANCE_PAY', 'KEY-B', '2026-11-02T10:00:00Z'),
    ('gift-3', 'gift-3', 0, 'GIFT', 'REDEEM', 'KEY-B', '2026-11-03T10:00:00Z');
INSERT INTO discord_users (discord_id, paid, username) VALUES ('111', true, 'alice'), ('222', false, 'bob');
"""


def _dsn(db: str) -> str:
    base, _, _ = URL.rpartition("/")
    return f"{base}/{db}"


@pytest.fixture
async def fresh_db():
    """A new empty database, dropped afterwards."""
    name = "hb_" + uuid.uuid4().hex[:10]
    admin = await asyncpg.connect(URL)
    await admin.execute(f'CREATE DATABASE "{name}"')
    await admin.close()
    yield name
    admin = await asyncpg.connect(URL)
    await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    await admin.close()


@pytest.fixture(params=["fresh", "prod-shaped"])
async def app_db(request, fresh_db):
    """A migrated database, built two ways: from nothing, and from the shape the
    live Supabase tables have (NOT NULL key with no default, GENERATED ALWAYS id,
    existing rows). The app must work on both; only the second is production."""
    if request.param == "prod-shaped":
        conn = await _connect(fresh_db)
        await conn.execute(PROD_SHAPE)
        await conn.close()
    await _migrate(fresh_db)
    return fresh_db


async def _connect(db: str) -> asyncpg.Connection:
    return await asyncpg.connect(_dsn(db))


def _alembic(db: str, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": _dsn(db), "PAYMENTS_ENABLED": "false"}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


async def _migrate(db: str, *args: str) -> None:
    result = await asyncio.to_thread(_alembic, db, *(args or ("upgrade", "head")))
    assert result.returncode == 0, result.stderr + result.stdout


async def test_migrating_a_production_shaped_database_loses_nothing(fresh_db):
    conn = await _connect(fresh_db)
    await conn.execute(PROD_SHAPE)
    before = await conn.fetch(
        "SELECT id, reference_id, amount, coin, network, key, verified_at FROM verified_payments ORDER BY id"
    )

    await _migrate(fresh_db)

    after = await conn.fetch(
        "SELECT id, reference_id, amount, coin, network, key, verified_at FROM verified_payments ORDER BY id"
    )
    assert [tuple(r) for r in after] == [tuple(r) for r in before], "existing rows changed"

    row = await conn.fetchrow(
        "SELECT status, source, note, created_by, voided_at, void_reason FROM verified_payments WHERE reference_id='tx-1'"
    )
    assert (row["status"], row["source"]) == ("completed", "auto")
    assert row["voided_at"] is None and row["void_reason"] is None

    assert await conn.fetchval("SELECT count(*) FROM discord_users") == 2

    # The columns an existing reader selects still work, unchanged.
    assert await conn.fetchval("SELECT count(*) FROM verified_payments WHERE coin = 'USDT'") == 2
    await conn.close()


async def test_migration_is_idempotent_and_reversible(fresh_db):
    conn = await _connect(fresh_db)
    await conn.execute(PROD_SHAPE)
    await _migrate(fresh_db)
    await _migrate(fresh_db)  # already at head: a no-op, not an error

    await _migrate(fresh_db, "downgrade", "base")
    tables = {r["tablename"] for r in await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
    assert {"admin_users", "admin_sessions", "auth_attempts", "audit_log", "app_settings"}.isdisjoint(tables)
    assert RESELLER_TABLES.isdisjoint(tables)
    # Payment data and the shared tables survive a downgrade.
    assert await conn.fetchval("SELECT count(*) FROM verified_payments") == 3
    await conn.close()


async def test_a_clean_database_gets_the_whole_schema(fresh_db):
    await _migrate(fresh_db)
    conn = await _connect(fresh_db)
    tables = {r["tablename"] for r in await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
    assert {
        "verified_payments",
        "discord_users",
        "admin_users",
        "admin_sessions",
        "auth_attempts",
        "audit_log",
        "app_settings",
        "alembic_version",
    } | RESELLER_TABLES <= tables
    await conn.close()


async def test_new_tables_are_locked_away_from_the_public_api_roles(fresh_db):
    """Supabase serves `public` over PostgREST with the anon key. The new tables
    hold password hashes and session tokens, so they must be unreachable."""
    admin = await asyncpg.connect(URL)
    for role in ("anon", "authenticated"):
        exists = await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname=$1", role)
        if not exists:
            await admin.execute(f"CREATE ROLE {role} NOLOGIN")
    await admin.close()

    conn = await _connect(fresh_db)
    await conn.execute(
        "CREATE TABLE verified_payments (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, reference_id text NOT NULL UNIQUE, amount numeric NOT NULL, coin text NOT NULL, network text, key text NOT NULL, order_id text, transaction_id text, verified_at timestamptz NOT NULL DEFAULT now())"
    )
    await conn.execute("GRANT ALL ON ALL TABLES IN SCHEMA public TO anon, authenticated")
    await conn.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO anon, authenticated")
    await _migrate(fresh_db)

    for table in ("admin_users", "admin_sessions", "auth_attempts", "audit_log", "app_settings", *RESELLER_TABLES):
        assert await conn.fetchval("SELECT relrowsecurity FROM pg_class WHERE relname=$1", table) is True, table
        for role in ("anon", "authenticated"):
            assert await conn.fetchval("SELECT has_table_privilege($1, $2, 'SELECT')", role, table) is False, (
                role,
                table,
            )
    await conn.close()


async def test_the_audit_log_is_append_only(fresh_db):
    await _migrate(fresh_db)
    conn = await _connect(fresh_db)
    await conn.execute("INSERT INTO audit_log (action) VALUES ('x')")
    with pytest.raises(asyncpg.RaiseError, match="append-only"):
        await conn.execute("UPDATE audit_log SET action='y'")
    with pytest.raises(asyncpg.RaiseError, match="append-only"):
        await conn.execute("DELETE FROM audit_log")
    assert await conn.fetchval("SELECT count(*) FROM audit_log") == 1
    await conn.close()


async def test_the_unique_constraint_arbitrates_a_real_race(app_db, monkeypatch):
    """20 concurrent claims of one reference over real connections: one winner."""
    from app.core.config import get_settings
    from app.db.session import create_engine, create_sessionmaker
    from app.modules.payments import repo

    monkeypatch.setenv("DATABASE_URL", _dsn(app_db))
    get_settings.cache_clear()
    engine = create_engine(get_settings())
    sm = create_sessionmaker(engine)

    claim = repo.Claim("tx-race", Decimal(6), "USDT", "TRX", transaction_id="tx-race")
    results = await asyncio.gather(*(repo.claim(sm, [claim]) for _ in range(20)))
    assert results.count(True) == 1 and results.count(False) == 19

    # Claiming then releasing frees it; completing it does not.
    await repo.release(sm, ["tx-race"])
    assert await repo.exists(sm, "tx-race") is False
    assert await repo.claim(sm, [claim]) is True
    await repo.finalize(sm, ["tx-race"], "LICENSE")
    await repo.release(sm, ["tx-race"])  # must not free a completed payment
    assert await repo.exists(sm, "tx-race") is True

    await engine.dispose()
    get_settings.cache_clear()


async def test_the_app_boots_and_serves_admin_login_on_postgres(app_db, monkeypatch):
    """End to end on the real driver (asyncpg): migrate, create an admin, log in,
    add and remove a transaction."""
    from fastapi.testclient import TestClient

    from app.core.config import get_settings
    from app.db.session import create_engine, create_sessionmaker
    from app.main import create_app
    from app.modules.auth import service

    monkeypatch.setenv("DATABASE_URL", _dsn(app_db))
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")
    get_settings.cache_clear()

    engine = create_engine(get_settings())
    async with create_sessionmaker(engine)() as db:
        await service.create_admin(db, "pg@example.com", "correct horse battery staple")
    await engine.dispose()

    def drive():
        with TestClient(create_app()) as c:
            r = c.post(
                "/api/admin/auth/login", json={"email": "pg@example.com", "password": "correct horse battery staple"}
            )
            assert r.status_code == 200, r.text
            h = {"X-CSRF-Token": r.json()["csrf_token"]}
            baseline = c.get("/api/admin/transactions").json()["total"]  # 0, or the seeded rows
            created = c.post(
                "/api/admin/transactions", headers=h, json={"reference_id": "pg-1", "amount": "6", "network": "TRX"}
            )
            assert created.status_code == 201, created.text
            tid = created.json()["id"]
            assert (
                c.post(
                    "/api/admin/transactions", headers=h, json={"reference_id": "pg-1", "amount": "6", "network": "TRX"}
                ).status_code
                == 409
            )
            assert (
                c.post(f"/api/admin/transactions/{tid}/void", headers=h, json={"reason": "postgres check"}).status_code
                == 200
            )
            assert c.get("/api/admin/transactions").json()["total"] == baseline
            assert c.get("/api/admin/overview").status_code == 200
            assert c.get("/api/admin/transactions/export.csv").status_code == 200
            # The dashboard's pricing choice is stored, applied and audited.
            assert c.get("/api/admin/settings/pricing").json()["source"] == "environment"
            assert c.put("/api/admin/settings/pricing", headers=h, json={"mode": "regular"}).status_code == 200
            assert c.get("/api/website/pricing").json()["mode"] == "regular"
            actions = [i["action"] for i in c.get("/api/admin/audit").json()["items"]]
            assert {"auth.login", "transaction.manual_add", "transaction.void", "settings.pricing_mode.update"} <= set(
                actions
            )

    await asyncio.to_thread(drive)
    get_settings.cache_clear()


async def test_the_pre_rebuild_api_can_keep_writing_during_the_cutover(fresh_db):
    """Between migrating production and switching the API over, the OLD API is still
    inserting rows with the OLD column list (no status/source). Those inserts must
    succeed and read back as completed/auto, or checkout breaks mid-deploy."""
    conn = await _connect(fresh_db)
    await conn.execute(PROD_SHAPE)
    await _migrate(fresh_db)

    await conn.execute(
        "INSERT INTO verified_payments (reference_id, transaction_id, amount, coin, network, key) "
        "VALUES ('old-api-1', 'old-api-1', 6, 'USDT', 'TRX', 'LICENSE-1')"
    )
    row = await conn.fetchrow("SELECT status, source, voided_at FROM verified_payments WHERE reference_id='old-api-1'")
    assert (row["status"], row["source"], row["voided_at"]) == ("completed", "auto", None)

    # Its unique constraint still stops a replay.
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO verified_payments (reference_id, amount, coin, key) VALUES ('old-api-1', 6, 'USDT', 'DUP')"
        )
    await conn.close()


async def test_the_orm_models_match_the_production_tables(app_db, monkeypatch):
    """Every column the models select must exist in the real tables. A column the
    model has but production lacks fails here, not at the first live request."""
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.db.models import DiscordUser, VerifiedPayment
    from app.db.session import create_engine, create_sessionmaker

    monkeypatch.setenv("DATABASE_URL", _dsn(app_db))
    get_settings.cache_clear()
    engine = create_engine(get_settings())
    try:
        async with create_sessionmaker(engine)() as db:
            payments = (await db.execute(select(VerifiedPayment))).scalars().all()
            users = (await db.execute(select(DiscordUser))).scalars().all()
            if payments:  # the prod-shaped database carries rows
                assert {p.reference_id for p in payments} >= {"tx-1", "order-2", "gift-3"}
                assert all(p.status == "completed" and p.source == "auto" for p in payments)
                assert {u.discord_id: u.paid for u in users} == {"111": True, "222": False}
    finally:
        await engine.dispose()
        get_settings.cache_clear()


async def test_a_manual_add_without_a_key_works_on_the_not_null_key_column(app_db, monkeypatch):
    """Production's `key` is NOT NULL with no default. A manual transaction entered
    without a license key must store '' rather than NULL."""
    from app.core.config import get_settings
    from app.db.session import create_engine, create_sessionmaker
    from app.modules.payments import repo

    monkeypatch.setenv("DATABASE_URL", _dsn(app_db))
    get_settings.cache_clear()
    engine = create_engine(get_settings())
    try:
        sm = create_sessionmaker(engine)
        assert await repo.claim(sm, [repo.Claim("claim-nokey", Decimal(6), "USDT", "TRX")]) is True
        conn = await _connect(app_db)
        assert await conn.fetchval("SELECT key FROM verified_payments WHERE reference_id='claim-nokey'") == ""
        await conn.close()
    finally:
        await engine.dispose()
        get_settings.cache_clear()


async def test_the_plain_sql_for_0002_matches_the_migration(fresh_db):
    """docs/prod_migration_0002.sql is what gets run on production, so it must
    leave the same result as Alembic: the table, locked down, stamped 0002, and
    safe to run twice."""
    from pathlib import Path

    admin = await asyncpg.connect(URL)
    for role in ("anon", "authenticated"):
        if not await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname=$1", role):
            await admin.execute(f"CREATE ROLE {role} NOLOGIN")
    await admin.close()

    await _migrate(fresh_db, "upgrade", "0001")
    conn = await _connect(fresh_db)
    await conn.execute("GRANT ALL ON ALL TABLES IN SCHEMA public TO anon, authenticated")
    sql_text = (Path(__file__).resolve().parents[2] / "docs" / "prod_migration_0002.sql").read_text(encoding="utf-8")
    await conn.execute(sql_text)
    await conn.execute(sql_text)  # idempotent

    assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0002"
    assert await conn.fetchval("SELECT relrowsecurity FROM pg_class WHERE relname='app_settings'") is True
    for role in ("anon", "authenticated"):
        assert await conn.fetchval("SELECT has_table_privilege($1, 'app_settings', 'SELECT')", role) is False
    cols = {
        r["column_name"]
        for r in await conn.fetch("SELECT column_name FROM information_schema.columns WHERE table_name='app_settings'")
    }
    assert cols == {"key", "value", "updated_at", "updated_by"}
    await conn.close()
    await _migrate(fresh_db)  # Alembic agrees it is already at head


async def _shape(conn) -> list[tuple]:
    """Everything about the reseller tables that two ways of building them could
    get different: columns, constraints, indexes, access."""
    tables = sorted(RESELLER_TABLES)
    out = []
    for query in (
        "SELECT table_name, column_name, data_type, is_nullable, column_default, is_identity, "
        "character_maximum_length, numeric_precision, numeric_scale "
        "FROM information_schema.columns WHERE table_name = ANY($1) ORDER BY 1, 2",
        "SELECT conrelid::regclass::text, conname::text, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid::regclass::text = ANY($1) ORDER BY 1, 2",
        "SELECT tablename::text, indexname::text, indexdef FROM pg_indexes WHERE tablename = ANY($1) ORDER BY 1, 2",
        "SELECT relname::text, relrowsecurity, has_table_privilege('anon', oid, 'SELECT') FROM pg_class "
        "WHERE relname = ANY($1) ORDER BY 1",
    ):
        out += [tuple(r) for r in await conn.fetch(query, tables)]
    return out


async def test_the_plain_sql_for_resellers_matches_the_migrations(fresh_db):
    admin = await asyncpg.connect(URL)
    for role in ("anon", "authenticated"):
        if not await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname=$1", role):
            await admin.execute(f"CREATE ROLE {role} NOLOGIN")
    await admin.close()

    await _migrate(fresh_db)
    conn = await _connect(fresh_db)
    by_alembic = await _shape(conn)
    await _migrate(fresh_db, "downgrade", "0002")

    for version in ("0003", "0004", "0005"):
        text = (API_DIR / "docs" / f"prod_migration_{version}.sql").read_text(encoding="utf-8")
        await conn.execute(text)
        await conn.execute(text)  # idempotent
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == version
    assert await _shape(conn) == by_alembic
    await conn.close()


@pytest.mark.parametrize("how", ["alembic", "plain sql"])
async def test_0004_moves_existing_resellers_to_their_invite_code(fresh_db, how):
    await _migrate(fresh_db, "upgrade", "0003")
    conn = await _connect(fresh_db)
    for rid, code, invite in (("1", "alice", "AbC123"), ("2", "bob", None)):
        await conn.execute(
            "INSERT INTO resellers (id, code, name, status, portal_key_hash, discord_invite_code, created_at) "
            "VALUES ($1, $2, $2, 'active', $1, $3, now())",
            *(rid, code, invite),
        )
    if how == "alembic":
        await _migrate(fresh_db)
    else:
        text = (API_DIR / "docs" / "prod_migration_0004.sql").read_text(encoding="utf-8")
        await conn.execute(text)
        await conn.execute(text)
    rows = await conn.fetch("SELECT code, old_codes FROM resellers ORDER BY id")
    assert [(r["code"], json.loads(r["old_codes"] or "null")) for r in rows] == [("AbC123", ["alice"]), ("bob", None)]
    await conn.close()


async def test_reseller_money_holds_up_on_postgres(app_db, monkeypatch):
    """The parts SQLite cannot vouch for: numeric sums, the savepoints behind
    "first one wins", and two payout requests arriving at once."""
    from types import SimpleNamespace

    from app.core.config import get_settings
    from app.db.models import Reseller
    from app.db.session import create_engine, create_sessionmaker
    from app.modules.payments import repo
    from app.modules.resellers import service
    from app.modules.resellers.attribution import find_referrer, record_sale

    monkeypatch.setenv("DATABASE_URL", _dsn(app_db))
    get_settings.cache_clear()
    engine = create_engine(get_settings())
    try:
        sm = create_sessionmaker(engine)
        async with sm() as db:
            db.add(Reseller(id="r1", code="alice", name="Alice", rates={"lifetime": "33.33"}, portal_key_hash="h"))
            await db.commit()

        payments = SimpleNamespace(sessionmaker=sm, guild=None)
        buyer = "100000000000000001"
        referrer = await find_referrer(payments, buyer, "alice")
        for tx in ("s-1", "s-2"):
            assert await repo.claim(sm, [repo.Claim(tx, Decimal(25), "USDT", "TRX")])
            await repo.finalize(sm, [tx], "KEY")
        # The same sale reported twice, and two first purchases at the same time.
        await asyncio.gather(*(record_sale(payments, referrer, tx) for tx in ("s-1", "s-2", "s-1")))

        async with sm() as db:
            stats = (await service.stats_for(db, ["r1"]))["r1"]
        plan_share = (Decimal(25) * Decimal("33.33") / 100).quantize(Decimal("0.01"))
        assert (stats.sales, stats.referrals, stats.balance) == (2, 1, plan_share * 2)

        async def ask():
            async with sm() as db:
                try:
                    return await service.request_payout(db, "r1", "BINANCE_PAY", "123456789")
                except service.Conflict:
                    return None

        from app.modules.resellers.clicks import click

        async def visit(new: bool):
            async with sm() as db:
                return await click(db, "alice", "discord", new)

        async with sm() as db:
            (await service.get(db, "r1")).discord_invite_code = "alice"
            await db.commit()
        assert set(await asyncio.gather(*(visit(n < 3) for n in range(12)))) == {"alice"}
        async with sm() as db:
            stats = (await service.stats_for(db, ["r1"]))["r1"]
        assert (stats.clicks_discord, stats.visitors_discord, stats.clicks_website) == (12, 3, 0)

        opened = [p for p in await asyncio.gather(*(ask() for _ in range(4))) if p]
        assert len(opened) == 1 and opened[0].amount == plan_share * 2
    finally:
        await engine.dispose()
        get_settings.cache_clear()
