"""Async database engine and session management."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from .config import get_settings

_engine: AsyncEngine | None = None
_maker: async_sessionmaker[AsyncSession] | None = None


def engine() -> AsyncEngine:
    global _engine, _maker
    if _engine is None:
        s = get_settings()
        _engine = create_async_engine(
            s.database_url, pool_size=10, max_overflow=20, pool_pre_ping=True, pool_recycle=1800
        )
        _maker = async_sessionmaker(_engine, expire_on_commit=False, autoflush=False)
    return _engine


def session_maker() -> async_sessionmaker[AsyncSession]:
    engine()
    assert _maker is not None
    return _maker


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Unit of work: commit on success, roll back on any error."""
    async with session_maker()() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


async def get_db() -> AsyncIterator[AsyncSession]:
    """The request's database session: committed when the endpoint returns, rolled back when it raises.

    Always declare it as ``Depends(get_db, scope="function")``. With the default request scope the framework
    runs the commit only after the response has been sent, so a client could read its ``201`` and ask for the
    new record before it existed (seen by the browser suite as an occasional ``404`` right after a create), and a
    commit that failed would follow a response that had already said it succeeded."""
    async with session_scope() as session:
        yield session


async def dispose() -> None:
    global _engine, _maker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _maker = None
