"""Async SQLAlchemy 2.0 engine, session factory and lifecycle management."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Final, Self

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, settings
from app.core.exceptions import DatabaseError
from app.core.logging import get_logger

log = get_logger(__name__)

#: Naming convention keeping Alembic autogenerate deterministic.
NAMING_CONVENTION: Final[dict[str, str]] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class DatabaseManager:
    """Owns the async engine and session factory for the process.

    The manager is a singleton: the engine holds a connection pool that must
    be created once at startup and disposed of once at shutdown.
    """

    _instance: Self | None = None

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        """Return the process-wide manager instance."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, config: Settings | None = None) -> None:
        """Initialise the manager without opening any connection."""
        if getattr(self, "_initialised", False):
            return
        self._settings: Settings = config or settings
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._initialised = True

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def engine(self) -> AsyncEngine:
        """Return the active engine.

        Raises:
            DatabaseError: If the engine has not been initialised yet.
        """
        if self._engine is None:
            raise DatabaseError("Database engine is not initialised.")
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """Return the configured session factory.

        Raises:
            DatabaseError: If the engine has not been initialised yet.
        """
        if self._session_factory is None:
            raise DatabaseError("Database session factory is not initialised.")
        return self._session_factory

    @property
    def is_connected(self) -> bool:
        """Whether the engine has been created."""
        return self._engine is not None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _build_connect_args(self) -> dict[str, Any]:
        """Build driver-level connection arguments for asyncpg."""
        connect_args: dict[str, Any] = {
            "timeout": self._settings.DB_CONNECT_TIMEOUT,
            "command_timeout": self._settings.DB_COMMAND_TIMEOUT,
            "server_settings": {"application_name": self._settings.APP_NAME},
        }
        if self._settings.database_requires_ssl:
            connect_args["ssl"] = "require"
        if self._settings.database_uses_pgbouncer:
            # Transaction poolers cannot keep server-side prepared statements.
            connect_args["statement_cache_size"] = 0
            connect_args["prepared_statement_cache_size"] = 0
        return connect_args

    async def connect(self) -> None:
        """Create the engine and session factory. Idempotent."""
        if self._engine is not None:
            log.debug("Database engine already initialised; skipping")
            return

        self._engine = create_async_engine(
            self._settings.async_database_url,
            echo=self._settings.DB_ECHO,
            pool_size=self._settings.DB_POOL_SIZE,
            max_overflow=self._settings.DB_MAX_OVERFLOW,
            pool_timeout=self._settings.DB_POOL_TIMEOUT,
            pool_recycle=self._settings.DB_POOL_RECYCLE,
            pool_pre_ping=True,
            future=True,
            connect_args=self._build_connect_args(),
        )
        self._session_factory = async_sessionmaker(
            bind=self._engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
            autocommit=False,
        )
        log.info("Database engine created (host={})", self._settings.database_host)

    async def disconnect(self) -> None:
        """Dispose of the engine and release every pooled connection."""
        if self._engine is None:
            return
        await self._engine.dispose()
        self._engine = None
        self._session_factory = None
        log.info("Database engine disposed")

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------
    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Yield a session that commits on success and rolls back on failure.

        Yields:
            An :class:`AsyncSession` bound to the engine.
        """
        async with self.session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def ping(self) -> bool:
        """Return ``True`` when a trivial query succeeds against the database."""
        try:
            async with self.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
            return True
        except Exception as exc:
            log.warning("Database ping failed: {}", exc)
            return False

    async def health(self) -> dict[str, Any]:
        """Return a health report for the database component."""
        started = time.perf_counter()
        healthy = await self.ping()
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        report: dict[str, Any] = {
            "healthy": healthy,
            "latency_ms": latency_ms,
            "host": self._settings.database_host,
        }
        if self._engine is not None:
            report["pool"] = self.pool_stats()
        return report

    def pool_stats(self) -> dict[str, Any]:
        """Return current connection-pool counters."""
        pool = self.engine.pool
        stats: dict[str, Any] = {}
        for attribute in ("size", "checkedin", "checkedout", "overflow"):
            getter = getattr(pool, attribute, None)
            if callable(getter):
                stats[attribute] = getter()
        return stats


#: Process-wide database manager.
db_manager: Final[DatabaseManager] = DatabaseManager()


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a transactional database session.

    Yields:
        An :class:`AsyncSession` committed on success, rolled back on error.
    """
    async with db_manager.session() as session:
        yield session


@asynccontextmanager
async def transaction(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Run a block of work inside a transaction, nesting when already in one.

    Repositories flush but never commit, so services use this helper to make a
    multi-step write atomic. When the caller's session already has an active
    transaction — which is the case for every request-scoped session — a
    ``SAVEPOINT`` is opened instead of a second top-level transaction, so a
    failure rolls back only this block.

    Args:
        session: Session to run the block on.

    Yields:
        The same session, inside a (possibly nested) transaction.
    """
    if session.in_transaction():
        async with session.begin_nested():
            yield session
    else:
        async with session.begin():
            yield session


#: A callable returning an async context manager that yields a session.
type SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Yield a self-managed session for work outside the request cycle.

    Use this in background tasks, scripts and scheduled jobs, where no FastAPI
    dependency is available to own the session lifetime.

    Yields:
        A session committed on success and rolled back on failure.
    """
    async with db_manager.session() as session:
        yield session


def get_session_factory() -> SessionFactory:
    """Return a factory that opens a self-managed session.

    Streaming endpoints outlive the request-scoped session — FastAPI closes a
    ``yield`` dependency before the response body is sent — so they open their
    own session from this factory instead. Injecting the factory rather than
    calling :func:`session_scope` directly keeps that path overridable, which is
    what lets the streaming tests run inside a rolled-back transaction.

    Returns:
        The session-scope context manager factory.
    """
    return session_scope


async def init_database() -> None:
    """Initialise the database engine during application startup."""
    await db_manager.connect()


async def close_database() -> None:
    """Dispose of the database engine during application shutdown."""
    await db_manager.disconnect()


async def check_database_health() -> dict[str, Any]:
    """Return the database health report."""
    return await db_manager.health()


__all__ = [
    "NAMING_CONVENTION",
    "DatabaseManager",
    "SessionFactory",
    "check_database_health",
    "close_database",
    "db_manager",
    "get_db_session",
    "get_session_factory",
    "init_database",
    "session_scope",
    "transaction",
]
