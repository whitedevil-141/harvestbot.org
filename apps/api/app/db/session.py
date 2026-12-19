"""Async engine and session factory."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    url = settings.async_database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set")

    if url.startswith("sqlite"):
        kwargs: dict = {}
        if ":memory:" in url:
            # One shared connection, or every checkout would see its own empty DB.
            kwargs = {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
        return create_async_engine(url, **kwargs)

    connect_args: dict = {}
    # Supabase's pooler runs pgbouncer in transaction mode, which cannot hold
    # asyncpg's server-side prepared statements.
    if "pooler.supabase.com" in url or ":6543" in url:
        connect_args = {"statement_cache_size": 0, "prepared_statement_cache_size": 0}
    return create_async_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args=connect_args,
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request. Services commit explicitly; anything left
    uncommitted is rolled back when the request ends."""
    factory = request.app.state.sessionmaker
    if factory is None:
        from fastapi import HTTPException

        raise HTTPException(503, "Database not configured")
    async with factory() as session:
        yield session
