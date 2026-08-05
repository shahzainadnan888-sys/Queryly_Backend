"""In-flight request de-duplication.

Two things arrive at a busy API that should not be executed twice: a client
that double-submits (an impatient tap, a retry after a slow response that
actually succeeded), and a stampede of callers asking for the identical thing at
the same moment.

Both are handled here, differently, because they want different answers:

* **Duplicate work with a side effect** — sending the same message to the same
  conversation again while the first one is still running — is *rejected*. The
  first request will finish and persist the exchange; replaying it would pay
  for a second completion and write the conversation twice.

* **Duplicate work with no side effect** — the same search, the same nearby
  lookup — is *coalesced*. The first caller performs the work; the others wait
  briefly and reuse whatever it publishes.

Both are best-effort and fail open. Losing Redis means duplicate work gets
through, which is a cost, not a correctness problem.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, settings
from app.core.constants import REQUEST_GUARD_NAMESPACE
from app.core.exceptions import DuplicateRequestError
from app.core.logging import get_logger
from app.core.security import hash_value
from app.services.metrics_service import MetricsService, metrics
from app.utils.serialization import dumps, try_loads

log = get_logger(__name__)

#: How long a waiting caller polls for the leader's answer.
_WAIT_TIMEOUT_SECONDS: Final[float] = 10.0
_POLL_INTERVAL_SECONDS: Final[float] = 0.15

#: Lifetime of a published result while the followers pick it up.
_RESULT_TTL_SECONDS: Final[int] = 30


class RequestQueueService:
    """Rejects duplicate submissions and coalesces identical work."""

    def __init__(
        self,
        *,
        cache: Redis | None = None,
        config: Settings | None = None,
        recorder: MetricsService | None = None,
    ) -> None:
        """Bind the service to a coordination store.

        Args:
            cache: Redis client holding the guards. ``None`` disables
                de-duplication, which lets every request through.
            config: Settings instance. Defaults to the global singleton.
            recorder: Metrics registry receiving rejection counts.
        """
        self._cache = cache
        self.settings = config or settings
        self.metrics = recorder or metrics

    @property
    def enabled(self) -> bool:
        """Whether de-duplication is active."""
        return self._cache is not None and self.settings.REQUEST_DEDUPLICATION_ENABLED

    # ------------------------------------------------------------------
    # Keys
    # ------------------------------------------------------------------
    def fingerprint(self, *parts: Any) -> str:
        """Return a digest identifying a piece of work.

        Args:
            *parts: Everything that makes two requests "the same": the caller,
                the endpoint, and the payload that decides the answer.

        Returns:
            A hex digest usable as a key segment.
        """
        return hash_value("|".join(str(part) for part in parts if part is not None))

    def _guard_key(self, scope: str, fingerprint: str) -> str:
        """Return the key marking one piece of work as in flight."""
        return ":".join(
            (self.settings.REDIS_KEY_PREFIX, REQUEST_GUARD_NAMESPACE, scope, fingerprint)
        )

    def _result_key(self, scope: str, fingerprint: str) -> str:
        """Return the key a leader publishes its answer under."""
        return ":".join(
            (self.settings.REDIS_KEY_PREFIX, REQUEST_GUARD_NAMESPACE, scope, fingerprint, "result")
        )

    # ------------------------------------------------------------------
    # Rejecting duplicates
    # ------------------------------------------------------------------
    async def guard(
        self, scope: str, fingerprint: str, *, ttl_seconds: int | None = None
    ) -> RequestGuard:
        """Claim a piece of work, refusing a second identical attempt.

        Args:
            scope: What kind of work this is, such as ``chat``.
            fingerprint: Digest from :meth:`fingerprint`.
            ttl_seconds: How long the claim survives if it is never released,
                which bounds the damage of a worker dying mid-request.

        Returns:
            A guard that releases the claim when it is closed.

        Raises:
            DuplicateRequestError: If the same work is already in flight.
        """
        ttl = ttl_seconds or self.settings.DUPLICATE_REQUEST_TTL_SECONDS
        key = self._guard_key(scope, fingerprint)
        if not self.enabled:
            return RequestGuard(self, key, held=False)

        token = uuid.uuid4().hex
        try:
            claimed = bool(await self._cache.set(key, token, ex=ttl, nx=True))  # type: ignore[union-attr]
        except (RedisError, OSError) as exc:
            log.warning("Duplicate guard unavailable ({}); allowing", type(exc).__name__)
            return RequestGuard(self, key, held=False)

        if not claimed:
            self.metrics.record_duplicate_request(scope)
            log.info("Rejected a duplicate {} request ({})", scope, fingerprint[:12])
            raise DuplicateRequestError(
                "An identical request is already being processed. "
                "Wait for it to finish before retrying."
            )
        return RequestGuard(self, key, held=True, token=token)

    async def release(self, key: str, token: str | None = None) -> None:
        """Release a claim.

        The token is compared before deleting, so a slow request whose claim has
        already expired and been re-taken by someone else cannot release the
        newer holder's claim.
        """
        if self._cache is None:
            return
        try:
            if token is None:
                await self._cache.delete(key)
                return
            current = await self._cache.get(key)
            if current == token:
                await self._cache.delete(key)
        except (RedisError, OSError):
            log.debug("Could not release the request guard {}", key)

    # ------------------------------------------------------------------
    # Coalescing identical work
    # ------------------------------------------------------------------
    async def run_once[ResultT](
        self,
        scope: str,
        fingerprint: str,
        factory: Callable[[], Awaitable[ResultT]],
        *,
        loader: Callable[[Any], ResultT] | None = None,
        ttl_seconds: int = _RESULT_TTL_SECONDS,
    ) -> ResultT:
        """Run work once across every caller asking for the same thing.

        The first caller runs ``factory`` and publishes the result; concurrent
        callers wait for it and reuse it. A caller that waits too long runs the
        work itself rather than failing — a slow answer beats no answer.

        Args:
            scope: What kind of work this is, such as ``places``.
            fingerprint: Digest from :meth:`fingerprint`.
            factory: Coroutine performing the work.
            loader: Rebuilds the domain object from the published payload.
                Without one the decoded JSON is returned as-is.
            ttl_seconds: How long the published result stays available.

        Returns:
            The result, whether computed here or reused from the leader.
        """
        if not self.enabled:
            return await factory()

        guard_key = self._guard_key(scope, fingerprint)
        result_key = self._result_key(scope, fingerprint)

        if await self._claim(guard_key, ttl_seconds):
            try:
                result = await factory()
            finally:
                await self.release(guard_key)
            await self._publish(result_key, result, ttl_seconds)
            return result

        waited = await self._await_leader(result_key, guard_key, loader)
        if waited is not None:
            log.debug("Reused an in-flight {} result", scope)
            return waited
        return await factory()

    async def _claim(self, key: str, ttl_seconds: int) -> bool:
        """Try to become the caller that performs the work."""
        if self._cache is None:
            return True
        try:
            return bool(await self._cache.set(key, "1", ex=ttl_seconds, nx=True))
        except (RedisError, OSError):
            return True

    async def _publish(self, key: str, value: Any, ttl_seconds: int) -> None:
        """Publish a result for the callers waiting on it."""
        if self._cache is None or value is None:
            return
        try:
            await self._cache.set(key, dumps(value), ex=ttl_seconds)
        except (RedisError, OSError, TypeError) as exc:
            log.debug("Could not publish an in-flight result: {}", type(exc).__name__)

    async def _await_leader[ResultT](
        self,
        result_key: str,
        guard_key: str,
        loader: Callable[[Any], ResultT] | None,
    ) -> ResultT | None:
        """Wait for the leader's published result.

        Returns:
            The result, or ``None`` when the leader gave up, died, or is simply
            taking longer than a caller should wait.
        """
        deadline = time.monotonic() + _WAIT_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)
            if self._cache is None:
                return None
            try:
                raw = await self._cache.get(result_key)
                if raw is not None:
                    payload = try_loads(raw)
                    if payload is None:
                        return None
                    return loader(payload) if loader is not None else payload
                if not await self._cache.exists(guard_key):
                    return None
            except (RedisError, OSError):
                return None
        log.info("Gave up waiting for an in-flight result; doing the work directly")
        return None

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def in_flight(self) -> int:
        """Return how many pieces of work are currently claimed."""
        if self._cache is None:
            return 0
        pattern = f"{self.settings.REDIS_KEY_PREFIX}:{REQUEST_GUARD_NAMESPACE}:*"
        total = 0
        try:
            async for key in self._cache.scan_iter(match=pattern, count=256):
                if not key.endswith(":result"):
                    total += 1
        except (RedisError, OSError):
            return 0
        return total


class RequestGuard:
    """A claim on a piece of work, released when the request finishes.

    Usable as an async context manager, which is how routes should hold it: the
    claim is then released on the way out whether the handler succeeded, raised
    or was cancelled by a disconnecting client.
    """

    __slots__ = ("_queue", "_token", "held", "key")

    def __init__(
        self,
        queue: RequestQueueService,
        key: str,
        *,
        held: bool,
        token: str | None = None,
    ) -> None:
        """Store the claim and how to release it."""
        self._queue = queue
        self.key = key
        self.held = held
        self._token = token

    async def __aenter__(self) -> RequestGuard:
        """Return the guard unchanged; the claim was taken on creation."""
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        """Release the claim."""
        await self.release()

    async def release(self) -> None:
        """Release the claim if this guard holds it."""
        if self.held:
            await self._queue.release(self.key, self._token)
            self.held = False


__all__ = ["RequestGuard", "RequestQueueService"]
