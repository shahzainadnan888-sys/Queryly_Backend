"""Base class for the service layer.

Services own business rules and orchestration; they receive their
collaborators (session, cache, settings) through the constructor so they stay
testable without a running application.
"""

from __future__ import annotations

from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.core.logging import get_logger


class BaseService:
    """Common plumbing shared by every service."""

    def __init__(
        self,
        *,
        session: AsyncSession | None = None,
        cache: Redis | None = None,
        config: Settings | None = None,
    ) -> None:
        """Store the collaborators used by the concrete service.

        Args:
            session: Optional database session for persistence work.
            cache: Optional Redis client for caching work.
            config: Settings instance. Defaults to the global singleton.
        """
        self._session = session
        self._cache = cache
        self.settings = config or settings
        self.log = get_logger(type(self).__name__)

    @property
    def session(self) -> AsyncSession:
        """Return the bound database session.

        Raises:
            RuntimeError: If the service was built without a session.
        """
        if self._session is None:
            raise RuntimeError(f"{type(self).__name__} was created without a database session.")
        return self._session

    @property
    def cache(self) -> Redis:
        """Return the bound Redis client.

        Raises:
            RuntimeError: If the service was built without a cache client.
        """
        if self._cache is None:
            raise RuntimeError(f"{type(self).__name__} was created without a cache client.")
        return self._cache

    @property
    def has_session(self) -> bool:
        """Whether a database session is available."""
        return self._session is not None

    @property
    def has_cache(self) -> bool:
        """Whether a cache client is available."""
        return self._cache is not None

    def cache_key(self, *parts: Any) -> str:
        """Build a namespaced cache key for this service.

        Args:
            *parts: Key segments appended after the service namespace.

        Returns:
            The fully qualified cache key.
        """
        segments = [self.settings.REDIS_KEY_PREFIX, type(self).__name__.lower()]
        segments.extend(str(part) for part in parts if part is not None)
        return ":".join(segments)


__all__ = ["BaseService"]
