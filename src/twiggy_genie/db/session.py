from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from twiggy_genie.config import get_database_url


def make_engine(database_url: str | None = None) -> AsyncEngine:
    return create_async_engine(get_database_url(database_url), pool_pre_ping=True)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def session_scope(
    database_url: str | None = None,
    engine: AsyncEngine | None = None,
) -> AsyncIterator[AsyncSession]:
    owns_engine = engine is None
    active_engine = make_engine(database_url) if engine is None else engine
    try:
        async with make_session_factory(active_engine)() as session:
            yield session
    finally:
        if owns_engine:
            await active_engine.dispose()


async def check_connection(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
