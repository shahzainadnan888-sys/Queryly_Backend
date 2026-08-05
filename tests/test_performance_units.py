"""Unit tests for caching, rate limiting, metrics, de-duplication and HTTP.

Redis is replaced by an in-memory double that behaves the way the real client
does for the handful of commands this layer uses — including expiry, ``NX`` and
pipelines — so the logic under test is exercised without a server. A second
double fails every command, which is how the fail-open behaviour is checked:
the interesting question is not what these components do when Redis works, but
what they do when it does not.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.constants import (
    LATENCY_BUCKETS_MS,
    RATE_LIMIT_EXEMPT_PATHS,
    CacheNamespace,
    CacheScope,
    MaintenanceTask,
    RateLimitSubject,
    RateLimitWindow,
    UpstreamName,
)
from app.core.exceptions import DuplicateRequestError
from app.core.http import build_client, build_limits, build_timeout, describe_http_policy
from app.core.rate_limit import RateLimiter, RateLimitPolicy, client_address
from app.services.cache_service import CacheService
from app.services.metrics_service import Histogram, MetricsService, track_upstream
from app.services.request_queue_service import RequestQueueService
from app.utils.serialization import dumps, loads, model_list_loader, model_loader, try_loads

SETTINGS = get_settings()


class FakeRedis:
    """An in-memory stand-in covering the commands this layer issues."""

    def __init__(self) -> None:
        """Start empty."""
        self.store: dict[str, str] = {}
        self.expiry: dict[str, float] = {}
        self.commands: list[str] = []

    # -- helpers ----------------------------------------------------------
    def _expired(self, key: str) -> bool:
        """Whether a key's lifetime has run out."""
        deadline = self.expiry.get(key)
        return deadline is not None and deadline <= time.monotonic()

    def _sweep(self, key: str) -> None:
        """Drop a key that has expired."""
        if self._expired(key):
            self.store.pop(key, None)
            self.expiry.pop(key, None)

    # -- commands ---------------------------------------------------------
    async def get(self, key: str) -> str | None:
        """Return a value, honouring expiry."""
        self.commands.append("get")
        self._sweep(key)
        return self.store.get(key)

    async def set(
        self, key: str, value: Any, *, ex: int | None = None, nx: bool = False
    ) -> bool | None:
        """Store a value, optionally only when absent."""
        self.commands.append("set")
        self._sweep(key)
        if nx and key in self.store:
            return None
        self.store[key] = str(value)
        if ex is not None:
            self.expiry[key] = time.monotonic() + ex
        return True

    async def delete(self, *keys: str) -> int:
        """Delete keys, returning how many existed."""
        self.commands.append("delete")
        removed = 0
        for key in keys:
            self._sweep(key)
            if self.store.pop(key, None) is not None:
                self.expiry.pop(key, None)
                removed += 1
        return removed

    async def exists(self, key: str) -> int:
        """Return whether a key is present."""
        self._sweep(key)
        return int(key in self.store)

    async def incr(self, key: str) -> int:
        """Increment a counter by one."""
        return await self.incrby(key, 1)

    async def incrby(self, key: str, amount: int) -> int:
        """Increment a counter by ``amount``."""
        self.commands.append("incrby")
        self._sweep(key)
        value = int(self.store.get(key, "0")) + amount
        self.store[key] = str(value)
        return value

    async def expire(self, key: str, seconds: int) -> bool:
        """Give a key a lifetime."""
        self._sweep(key)
        if key not in self.store:
            return False
        self.expiry[key] = time.monotonic() + seconds
        return True

    async def ttl(self, key: str) -> int:
        """Return the seconds left, ``-1`` without expiry, ``-2`` when gone."""
        self._sweep(key)
        if key not in self.store:
            return -2
        deadline = self.expiry.get(key)
        if deadline is None:
            return -1
        return max(0, int(deadline - time.monotonic()))

    async def mget(self, keys: list[str]) -> list[str | None]:
        """Return several values at once."""
        return [await self.get(key) for key in keys]

    async def scan_iter(self, match: str | None = None, count: int = 100) -> Any:
        """Yield keys matching a glob."""
        import fnmatch

        for key in list(self.store):
            self._sweep(key)
            if key in self.store and (match is None or fnmatch.fnmatch(key, match)):
                yield key

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        """Return a pipeline queuing commands until executed."""
        return FakePipeline(self)


class FakePipeline:
    """A pipeline that records commands and applies them on execute."""

    def __init__(self, client: FakeRedis) -> None:
        """Bind the pipeline to its client."""
        self._client = client
        self._queued: list[tuple[str, tuple[Any, ...]]] = []

    async def __aenter__(self) -> FakePipeline:
        """Enter the pipeline context."""
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        """Leave the pipeline context."""
        return None

    def incr(self, key: str) -> None:
        """Queue an increment by one."""
        self._queued.append(("incrby", (key, 1)))

    def incrby(self, key: str, amount: int) -> None:
        """Queue an increment."""
        self._queued.append(("incrby", (key, amount)))

    def ttl(self, key: str) -> None:
        """Queue a TTL read."""
        self._queued.append(("ttl", (key,)))

    async def execute(self) -> list[Any]:
        """Run the queued commands in order."""
        results = []
        for command, args in self._queued:
            results.append(await getattr(self._client, command)(*args))
        self._queued.clear()
        return results


class BrokenRedis:
    """A stand-in whose every command fails, like an unreachable server."""

    def __getattr__(self, name: str) -> Any:
        """Return a callable that always raises."""

        async def fail(*args: Any, **kwargs: Any) -> Any:
            """Raise as an unreachable Redis would."""
            raise ConnectionError("Redis is unreachable.")

        if name == "pipeline":

            def pipeline(*args: Any, **kwargs: Any) -> Any:
                """Raise as soon as the pipeline is used."""
                raise ConnectionError("Redis is unreachable.")

            return pipeline
        if name == "scan_iter":

            async def scan_iter(*args: Any, **kwargs: Any) -> Any:
                """Raise while iterating."""
                raise ConnectionError("Redis is unreachable.")
                yield ""  # pragma: no cover - unreachable, defines the generator

            return scan_iter
        return fail


@pytest.fixture
def redis() -> FakeRedis:
    """Return a working in-memory Redis double."""
    return FakeRedis()


@pytest.fixture
def recorder() -> MetricsService:
    """Return a metrics registry with no history."""
    registry = MetricsService()
    registry.reset()
    return registry


@pytest.fixture
def cache(redis: FakeRedis, recorder: MetricsService) -> CacheService:
    """Return a cache backed by the working double."""
    return CacheService(cache=redis, config=SETTINGS, recorder=recorder)


class Sample(BaseModel):
    """A small model used to check round-tripping."""

    name: str
    count: int = 0


class TestSerialization:
    """Cached values survive the trip through JSON."""

    def test_models_uuids_and_times_encode(self) -> None:
        from datetime import UTC, datetime

        payload = dumps(
            {
                "model": Sample(name="x", count=2),
                "id": uuid.UUID(int=7),
                "when": datetime(2026, 8, 3, tzinfo=UTC),
                "tags": {"b", "a"},
            }
        )
        decoded = loads(payload)

        assert decoded["model"] == {"name": "x", "count": 2}
        assert decoded["id"] == str(uuid.UUID(int=7))
        assert decoded["when"].startswith("2026-08-03")
        assert sorted(decoded["tags"]) == ["a", "b"]

    def test_an_unserialisable_value_is_refused(self) -> None:
        """Better to fail loudly than to cache an object's repr."""
        with pytest.raises(TypeError):
            dumps({"socket": object()})

    def test_corrupt_payloads_decode_to_none(self) -> None:
        assert try_loads("{not json") is None
        assert try_loads(None) is None

    def test_model_loaders_rebuild_domain_objects(self) -> None:
        one = model_loader(Sample)({"name": "a"})
        many = model_list_loader(Sample)([{"name": "a"}, {"name": "b"}])

        assert one == Sample(name="a")
        assert [item.name for item in many] == ["a", "b"]

    def test_a_list_loader_rejects_a_non_list(self) -> None:
        with pytest.raises(ValueError, match="not a list"):
            model_list_loader(Sample)({"name": "a"})


class TestCacheKeys:
    """Keys are namespaced, bounded and versioned."""

    async def test_a_key_carries_the_prefix_and_namespace(self, cache: CacheService) -> None:
        key = await cache.build_key(CacheNamespace.PROFILE, "abc")

        assert key.startswith(f"{SETTINGS.REDIS_KEY_PREFIX}:cache:profile")
        assert key.endswith("abc")

    async def test_a_long_segment_is_hashed(self, cache: CacheService) -> None:
        key = await cache.build_key(CacheNamespace.PROFILE, "x" * 500)

        assert "x" * 100 not in key
        assert len(key) < 200

    async def test_a_scoped_key_embeds_the_version(self, cache: CacheService) -> None:
        user_id = uuid.uuid4()
        before = await cache.build_key(
            CacheNamespace.PROFILE, scope=CacheScope.USER, scope_id=user_id
        )

        await cache.invalidate_user(user_id)
        after = await cache.build_key(
            CacheNamespace.PROFILE, scope=CacheScope.USER, scope_id=user_id
        )

        assert "v0" in before
        assert "v1" in after
        assert before != after

    async def test_scopes_are_independent(self, cache: CacheService) -> None:
        first, second = uuid.uuid4(), uuid.uuid4()
        await cache.invalidate_user(first)

        assert await cache.version(CacheScope.USER, first) == 1
        assert await cache.version(CacheScope.USER, second) == 0

    def test_each_namespace_resolves_a_ttl(self, cache: CacheService) -> None:
        for namespace in CacheNamespace:
            assert cache.ttl_for(namespace) > 0

    def test_the_profile_ttl_comes_from_settings(self, cache: CacheService) -> None:
        assert cache.ttl_for(CacheNamespace.PROFILE) == SETTINGS.PROFILE_CACHE_TTL_SECONDS
        assert cache.ttl_for(CacheNamespace.HEALTH) == SETTINGS.HEALTH_CACHE_TTL_SECONDS

    def test_an_unknown_namespace_falls_back_to_the_default(self, cache: CacheService) -> None:
        assert cache.ttl_for("something-new") == SETTINGS.CACHE_DEFAULT_TTL_SECONDS


class TestCacheReadsAndWrites:
    """Values round-trip, and misses are counted."""

    async def test_a_value_round_trips(self, cache: CacheService) -> None:
        key = await cache.build_key(CacheNamespace.PROFILE, "1")
        await cache.set(key, Sample(name="ada", count=3), namespace=CacheNamespace.PROFILE)

        got = await cache.get(key, namespace=CacheNamespace.PROFILE, loader=model_loader(Sample))

        assert got == Sample(name="ada", count=3)

    async def test_a_miss_returns_none_and_is_counted(
        self, cache: CacheService, recorder: MetricsService
    ) -> None:
        assert await cache.get("nope", namespace=CacheNamespace.PROFILE) is None
        assert recorder.cache_snapshot()["misses"] == 1

    async def test_a_hit_is_counted(self, cache: CacheService, recorder: MetricsService) -> None:
        await cache.set("k", {"a": 1}, namespace=CacheNamespace.PROFILE)
        await cache.get("k", namespace=CacheNamespace.PROFILE)

        snapshot = recorder.cache_snapshot()
        assert snapshot["hits"] == 1
        assert snapshot["hit_rate"] == 1.0

    async def test_an_entry_receives_the_namespace_ttl(
        self, cache: CacheService, redis: FakeRedis
    ) -> None:
        await cache.set("k", {"a": 1}, namespace=CacheNamespace.HEALTH)

        assert 0 < await redis.ttl("k") <= SETTINGS.HEALTH_CACHE_TTL_SECONDS

    async def test_a_rejected_payload_is_a_miss_and_is_dropped(
        self, cache: CacheService, redis: FakeRedis
    ) -> None:
        """A schema change between deployments must not poison the cache."""
        await cache.set("k", {"unexpected": True}, namespace=CacheNamespace.PROFILE)

        got = await cache.get("k", namespace=CacheNamespace.PROFILE, loader=model_loader(Sample))

        assert got is None
        assert await redis.get("k") is None

    async def test_an_oversized_payload_is_not_stored(
        self, cache: CacheService, redis: FakeRedis
    ) -> None:
        await cache.set("k", {"blob": "x" * (600 * 1024)}, namespace=CacheNamespace.PROFILE)

        assert await redis.get("k") is None

    async def test_absence_is_remembered(self, cache: CacheService) -> None:
        """A miss that costs a query is worth caching too."""
        calls = 0

        async def factory() -> None:
            nonlocal calls
            calls += 1
            return None

        first = await cache.get_or_set("k", factory, namespace=CacheNamespace.PROFILE)
        second = await cache.get_or_set("k", factory, namespace=CacheNamespace.PROFILE)

        assert first is None
        assert second is None
        assert calls == 1

    async def test_get_or_set_computes_once(self, cache: CacheService) -> None:
        calls = 0

        async def factory() -> dict[str, int]:
            nonlocal calls
            calls += 1
            return {"n": calls}

        first = await cache.get_or_set("k", factory, namespace=CacheNamespace.PROFILE)
        second = await cache.get_or_set("k", factory, namespace=CacheNamespace.PROFILE)

        assert first == second == {"n": 1}
        assert calls == 1

    async def test_disabling_the_cache_bypasses_redis(
        self, redis: FakeRedis, recorder: MetricsService
    ) -> None:
        disabled = SETTINGS.model_copy(update={"CACHE_ENABLED": False})
        service = CacheService(cache=redis, config=disabled, recorder=recorder)

        calls = 0

        async def factory() -> int:
            nonlocal calls
            calls += 1
            return calls

        assert await service.get_or_set("k", factory) == 1
        assert await service.get_or_set("k", factory) == 2
        assert redis.store == {}


class TestCacheDegradation:
    """An unreachable cache is a miss, never an error."""

    @pytest.fixture
    def broken(self, recorder: MetricsService) -> CacheService:
        return CacheService(cache=BrokenRedis(), config=SETTINGS, recorder=recorder)  # type: ignore[arg-type]

    async def test_a_read_failure_is_a_miss(self, broken: CacheService) -> None:
        assert await broken.get("k", namespace=CacheNamespace.PROFILE) is None

    async def test_a_write_failure_is_swallowed(self, broken: CacheService) -> None:
        assert await broken.set("k", {"a": 1}, namespace=CacheNamespace.PROFILE) is False

    async def test_the_factory_still_runs(self, broken: CacheService) -> None:
        assert await broken.get_or_set("k", lambda: _value(7)) == 7

    async def test_an_invalidation_failure_is_swallowed(self, broken: CacheService) -> None:
        assert await broken.invalidate_user(uuid.uuid4()) == 0

    async def test_failures_are_counted(
        self, broken: CacheService, recorder: MetricsService
    ) -> None:
        await broken.get("k", namespace=CacheNamespace.PROFILE)

        assert recorder.cache_snapshot()["errors"] >= 1


async def _value(number: int) -> int:
    """Return a value from a coroutine, for the fail-open tests."""
    return number


class TestCacheInvalidation:
    """Bumping a version orphans every key built from it."""

    async def test_invalidation_hides_earlier_entries(self, cache: CacheService) -> None:
        user_id = uuid.uuid4()
        key = await cache.build_key(
            CacheNamespace.PROFILE, "me", scope=CacheScope.USER, scope_id=user_id
        )
        await cache.set(key, {"name": "before"}, namespace=CacheNamespace.PROFILE)

        await cache.invalidate_user(user_id)
        new_key = await cache.build_key(
            CacheNamespace.PROFILE, "me", scope=CacheScope.USER, scope_id=user_id
        )

        assert new_key != key
        assert await cache.get(new_key, namespace=CacheNamespace.PROFILE) is None

    async def test_one_users_invalidation_leaves_another_alone(self, cache: CacheService) -> None:
        keeper, changer = uuid.uuid4(), uuid.uuid4()
        keeper_key = await cache.build_key(
            CacheNamespace.PROFILE, scope=CacheScope.USER, scope_id=keeper
        )
        await cache.set(keeper_key, {"n": 1}, namespace=CacheNamespace.PROFILE)

        await cache.invalidate_user(changer)

        assert await cache.get(keeper_key, namespace=CacheNamespace.PROFILE) == {"n": 1}

    async def test_clearing_a_namespace_removes_its_entries(self, cache: CacheService) -> None:
        key = await cache.build_key(CacheNamespace.PROFILE, "a")
        other = await cache.build_key(CacheNamespace.HEALTH, "b")
        await cache.set(key, {"a": 1}, namespace=CacheNamespace.PROFILE)
        await cache.set(other, {"b": 1}, namespace=CacheNamespace.HEALTH)

        removed = await cache.clear_namespace(CacheNamespace.PROFILE)

        assert removed == 1
        assert await cache.get(other, namespace=CacheNamespace.HEALTH) == {"b": 1}

    async def test_stats_report_entries_per_namespace(self, cache: CacheService) -> None:
        key = await cache.build_key(CacheNamespace.PROFILE, "a")
        await cache.set(key, {"a": 1}, namespace=CacheNamespace.PROFILE)

        stats = await cache.stats()

        assert stats["enabled"] is True
        assert stats["namespaces"]["profile"]["entries"] == 1


class TestRateLimiter:
    """Counters bound traffic per subject, endpoint and window."""

    @pytest.fixture
    def limiter(self, redis: FakeRedis, recorder: MetricsService) -> RateLimiter:
        return RateLimiter(cache=redis, config=SETTINGS, recorder=recorder)

    async def test_the_first_request_is_allowed(self, limiter: RateLimiter) -> None:
        result = await limiter.check(
            subject="1.2.3.4",
            subject_kind=RateLimitSubject.IP,
            endpoint="/api/v1/chat",
            policy=RateLimitPolicy(per_minute=2, per_hour=10),
        )

        assert result.allowed is True
        assert result.remaining == 1

    async def test_the_allowance_runs_out(self, limiter: RateLimiter) -> None:
        policy = RateLimitPolicy(per_minute=2, per_hour=10)
        for _ in range(2):
            await limiter.check(
                subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
            )

        third = await limiter.check(
            subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
        )

        assert third.allowed is False
        assert third.window is RateLimitWindow.MINUTE
        assert third.retry_after >= 1

    async def test_the_hourly_window_also_bites(self, limiter: RateLimiter) -> None:
        policy = RateLimitPolicy(per_minute=100, per_hour=3)
        for _ in range(3):
            await limiter.check(
                subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
            )

        fourth = await limiter.check(
            subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
        )

        assert fourth.allowed is False
        assert fourth.window is RateLimitWindow.HOUR

    async def test_subjects_are_counted_separately(self, limiter: RateLimiter) -> None:
        policy = RateLimitPolicy(per_minute=1, per_hour=10)
        await limiter.check(
            subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
        )

        other = await limiter.check(
            subject="b", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
        )

        assert other.allowed is True

    async def test_endpoints_are_counted_separately(self, limiter: RateLimiter) -> None:
        policy = RateLimitPolicy(per_minute=1, per_hour=10)
        await limiter.check(
            subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
        )

        other = await limiter.check(
            subject="a", subject_kind=RateLimitSubject.IP, endpoint="/y", policy=policy
        )

        assert other.allowed is True

    async def test_accounts_and_addresses_do_not_share_a_budget(self, limiter: RateLimiter) -> None:
        policy = RateLimitPolicy(per_minute=1, per_hour=10)
        await limiter.check(
            subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
        )

        as_user = await limiter.check(
            subject="a", subject_kind=RateLimitSubject.USER, endpoint="/x", policy=policy
        )

        assert as_user.allowed is True

    async def test_a_rejection_is_counted(
        self, limiter: RateLimiter, recorder: MetricsService
    ) -> None:
        policy = RateLimitPolicy(per_minute=1, per_hour=10, name="ai")
        for _ in range(2):
            await limiter.check(
                subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x", policy=policy
            )

        assert recorder.snapshot()["rate_limiting"]["rejected"] == 1

    async def test_headers_describe_the_limit(self, limiter: RateLimiter) -> None:
        result = await limiter.check(
            subject="a",
            subject_kind=RateLimitSubject.IP,
            endpoint="/x",
            policy=RateLimitPolicy(per_minute=5, per_hour=50),
        )
        headers = result.headers()

        assert headers["X-RateLimit-Limit"] == "5"
        assert headers["X-RateLimit-Remaining"] == "4"
        assert int(headers["X-RateLimit-Reset"]) > 0

    async def test_disabling_the_limiter_allows_everything(self, redis: FakeRedis) -> None:
        disabled = SETTINGS.model_copy(update={"RATE_LIMIT_ENABLED": False})
        limiter = RateLimiter(cache=redis, config=disabled)

        for _ in range(50):
            result = await limiter.check(
                subject="a",
                subject_kind=RateLimitSubject.IP,
                endpoint="/x",
                policy=RateLimitPolicy(per_minute=1, per_hour=1),
            )

        assert result.allowed is True

    async def test_an_unreachable_store_lets_traffic_through(self) -> None:
        """A broken limiter must not become a broken API."""
        limiter = RateLimiter(cache=BrokenRedis(), config=SETTINGS)  # type: ignore[arg-type]

        result = await limiter.check(
            subject="a",
            subject_kind=RateLimitSubject.IP,
            endpoint="/x",
            policy=RateLimitPolicy(per_minute=1, per_hour=1),
        )

        assert result.allowed is True

    async def test_the_counter_always_has_an_expiry(
        self, limiter: RateLimiter, redis: FakeRedis
    ) -> None:
        """A counter without a TTL would be a permanent ban."""
        await limiter.check(subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x")

        lifetimes = [await redis.ttl(key) for key in list(redis.store)]
        assert lifetimes and all(seconds > 0 for seconds in lifetimes)

    async def test_usage_can_be_read_without_consuming(self, limiter: RateLimiter) -> None:
        await limiter.check(subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x")

        usage = await limiter.peek(subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x")
        again = await limiter.peek(subject="a", subject_kind=RateLimitSubject.IP, endpoint="/x")

        assert usage["minute"] == again["minute"] == 1

    def test_the_probes_are_exempt(self) -> None:
        """Health checks must work precisely when the service is overloaded."""
        assert "/api/v1/health" in RATE_LIMIT_EXEMPT_PATHS
        assert "/api/v1/health/ready" in RATE_LIMIT_EXEMPT_PATHS


class TestClientAddress:
    """Proxy headers are believed only when a proxy is configured."""

    def test_the_peer_is_used_by_default(self) -> None:
        address = client_address(
            forwarded_for="9.9.9.9", real_ip="8.8.8.8", peer="10.0.0.1", trust_proxy=False
        )

        assert address == "10.0.0.1"

    def test_a_trusted_proxy_header_wins(self) -> None:
        address = client_address(
            forwarded_for="9.9.9.9, 10.0.0.5", real_ip=None, peer="10.0.0.1", trust_proxy=True
        )

        assert address == "9.9.9.9"

    def test_an_unknown_caller_shares_one_bucket(self) -> None:
        """Without an address, callers share a budget rather than skip one."""
        assert (
            client_address(forwarded_for=None, real_ip=None, peer=None, trust_proxy=True)
            == "unknown"
        )


class TestRequestDeduplication:
    """Identical in-flight work is rejected or reused."""

    @pytest.fixture
    def queue(self, redis: FakeRedis, recorder: MetricsService) -> RequestQueueService:
        return RequestQueueService(cache=redis, config=SETTINGS, recorder=recorder)

    async def test_the_same_work_twice_is_rejected(self, queue: RequestQueueService) -> None:
        fingerprint = queue.fingerprint("chat", "user", "hello")
        await queue.guard("chat", fingerprint)

        with pytest.raises(DuplicateRequestError):
            await queue.guard("chat", fingerprint)

    async def test_releasing_lets_the_next_one_through(self, queue: RequestQueueService) -> None:
        fingerprint = queue.fingerprint("chat", "user", "hello")
        guard = await queue.guard("chat", fingerprint)
        await guard.release()

        second = await queue.guard("chat", fingerprint)

        assert second.held is True

    async def test_the_guard_releases_on_the_way_out(self, queue: RequestQueueService) -> None:
        fingerprint = queue.fingerprint("chat", "user", "hello")
        async with await queue.guard("chat", fingerprint):
            pass

        assert (await queue.guard("chat", fingerprint)).held is True

    async def test_the_guard_releases_after_a_failure(self, queue: RequestQueueService) -> None:
        """A handler that raises must not lock its caller out."""
        fingerprint = queue.fingerprint("chat", "user", "hello")
        with pytest.raises(RuntimeError):
            async with await queue.guard("chat", fingerprint):
                raise RuntimeError("boom")

        assert (await queue.guard("chat", fingerprint)).held is True

    async def test_different_work_is_unaffected(self, queue: RequestQueueService) -> None:
        await queue.guard("chat", queue.fingerprint("chat", "user", "hello"))

        other = await queue.guard("chat", queue.fingerprint("chat", "user", "goodbye"))

        assert other.held is True

    async def test_rejections_are_counted(
        self, queue: RequestQueueService, recorder: MetricsService
    ) -> None:
        fingerprint = queue.fingerprint("chat", "user", "hello")
        await queue.guard("chat", fingerprint)
        with pytest.raises(DuplicateRequestError):
            await queue.guard("chat", fingerprint)

        assert recorder.snapshot()["rate_limiting"]["duplicates_rejected"] == 1

    async def test_identical_work_runs_once(self, queue: RequestQueueService) -> None:
        calls = 0

        async def work() -> dict[str, int]:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            return {"value": calls}

        fingerprint = queue.fingerprint("places", "here")
        results = await asyncio.gather(
            queue.run_once("places", fingerprint, work),
            queue.run_once("places", fingerprint, work),
        )

        assert calls == 1
        assert results[0] == results[1] == {"value": 1}

    async def test_an_unreachable_store_allows_the_work(self) -> None:
        queue = RequestQueueService(cache=BrokenRedis(), config=SETTINGS)  # type: ignore[arg-type]

        guard = await queue.guard("chat", "abc")

        assert guard.held is False

    async def test_deduplication_can_be_disabled(self, redis: FakeRedis) -> None:
        disabled = SETTINGS.model_copy(update={"REQUEST_DEDUPLICATION_ENABLED": False})
        queue = RequestQueueService(cache=redis, config=disabled)

        first = await queue.guard("chat", "abc")
        second = await queue.guard("chat", "abc")

        assert first.held is False
        assert second.held is False


class TestMetrics:
    """Counters, histograms and percentiles."""

    def test_requests_are_counted_by_status_class(self, recorder: MetricsService) -> None:
        recorder.record_request(
            method="GET", path="/x", status_code=200, duration_ms=10, slow_threshold_ms=1000
        )
        recorder.record_request(
            method="GET", path="/x", status_code=404, duration_ms=5, slow_threshold_ms=1000
        )
        recorder.record_request(
            method="GET", path="/x", status_code=500, duration_ms=5, slow_threshold_ms=1000
        )

        snapshot = recorder.request_snapshot()
        assert snapshot["total"] == 3
        assert snapshot["client_errors"] == 1
        assert snapshot["server_errors"] == 1
        assert snapshot["by_status_class"] == {"2xx": 1, "4xx": 1, "5xx": 1}

    def test_a_slow_request_is_flagged_and_sampled(self, recorder: MetricsService) -> None:
        is_slow = recorder.record_request(
            method="POST",
            path="/api/v1/chat",
            status_code=200,
            duration_ms=2500,
            slow_threshold_ms=1000,
            request_id="abc",
        )

        snapshot = recorder.request_snapshot()
        assert is_slow is True
        assert snapshot["slow"] == 1
        assert snapshot["slowest_recent"][0]["request_id"] == "abc"

    def test_the_slow_sample_is_bounded(self, recorder: MetricsService) -> None:
        for index in range(50):
            recorder.record_request(
                method="GET",
                path="/x",
                status_code=200,
                duration_ms=5000,
                slow_threshold_ms=10,
                request_id=str(index),
            )

        assert len(recorder.request_snapshot()["slowest_recent"]) == 20

    def test_endpoints_are_tracked_separately(self, recorder: MetricsService) -> None:
        recorder.record_request(
            method="GET", path="/a", status_code=200, duration_ms=1, slow_threshold_ms=1000
        )
        recorder.record_request(
            method="GET", path="/b", status_code=200, duration_ms=1, slow_threshold_ms=1000
        )

        assert set(recorder.request_snapshot()["endpoints"]) == {"GET /a", "GET /b"}

    def test_the_endpoint_table_is_bounded(self, recorder: MetricsService) -> None:
        """A 404 scanner must not grow the metrics without limit."""
        for index in range(150):
            recorder.record_request(
                method="GET",
                path=f"/scan/{index}",
                status_code=404,
                duration_ms=1,
                slow_threshold_ms=1000,
            )

        endpoints = recorder.request_snapshot()["endpoints"]
        assert len(endpoints) <= 101
        assert "other" in endpoints

    def test_cache_rates_are_computed(self, recorder: MetricsService) -> None:
        recorder.record_cache_hit("profile")
        recorder.record_cache_hit("profile")
        recorder.record_cache_miss("profile")

        snapshot = recorder.cache_snapshot()
        assert snapshot["hit_rate"] == pytest.approx(0.6667, abs=1e-3)
        assert snapshot["miss_rate"] == pytest.approx(0.3333, abs=1e-3)
        assert snapshot["namespaces"]["profile"]["hits"] == 2

    def test_rates_are_zero_before_any_lookup(self, recorder: MetricsService) -> None:
        assert recorder.cache_snapshot()["hit_rate"] == 0.0

    async def test_upstream_latency_is_recorded(self, recorder: MetricsService) -> None:
        async with track_upstream(UpstreamName.GROQ, recorder=recorder):
            await asyncio.sleep(0.01)

        stats = recorder.upstream_snapshot()["groq"]
        assert stats["calls"] == 1
        assert stats["failures"] == 0
        assert stats["average_ms"] >= 5

    async def test_an_upstream_failure_is_recorded_and_re_raised(
        self, recorder: MetricsService
    ) -> None:
        with pytest.raises(RuntimeError):
            async with track_upstream(UpstreamName.TAVILY, recorder=recorder):
                raise RuntimeError("provider exploded")

        stats = recorder.upstream_snapshot()["tavily"]
        assert stats["calls"] == 1
        assert stats["failures"] == 1

    async def test_a_timeout_is_distinguished(self, recorder: MetricsService) -> None:
        with pytest.raises(TimeoutError):
            async with track_upstream(UpstreamName.OVERPASS, recorder=recorder):
                raise TimeoutError

        assert recorder.upstream_snapshot()["overpass"]["timeouts"] == 1

    def test_background_task_runs_are_recorded(self, recorder: MetricsService) -> None:
        recorder.record_task(MaintenanceTask.LOGS.value, duration_ms=12.0, items=3, failed=False)
        recorder.record_task(MaintenanceTask.LOGS.value, duration_ms=8.0, failed=True)

        stats = recorder.snapshot()["background_tasks"]["logs"]
        assert stats["runs"] == 2
        assert stats["failures"] == 1
        assert stats["items"] == 3

    def test_resetting_clears_everything(self, recorder: MetricsService) -> None:
        recorder.record_request(
            method="GET", path="/x", status_code=200, duration_ms=1, slow_threshold_ms=1000
        )

        recorder.reset()

        assert recorder.request_snapshot()["total"] == 0

    def test_the_snapshot_has_every_section(self, recorder: MetricsService) -> None:
        snapshot = recorder.snapshot()

        assert set(snapshot) >= {
            "uptime_seconds",
            "requests",
            "cache",
            "upstreams",
            "rate_limiting",
            "streaming",
            "background_tasks",
        }


class TestHistogram:
    """Durations summarise without keeping every sample."""

    def test_an_empty_histogram_reports_zero(self) -> None:
        histogram = Histogram()

        assert histogram.average_ms == 0.0
        assert histogram.quantile_ms(0.95) == 0.0

    def test_the_average_is_exact(self) -> None:
        histogram = Histogram()
        for value in (10.0, 20.0, 30.0):
            histogram.record(value)

        assert histogram.average_ms == 20.0
        assert histogram.max_ms == 30.0

    def test_a_percentile_lands_in_a_bucket(self) -> None:
        histogram = Histogram()
        for _ in range(99):
            histogram.record(5.0)
        histogram.record(900.0)

        assert histogram.quantile_ms(0.50) == 5.0
        assert histogram.quantile_ms(0.99) >= 5.0

    def test_values_past_the_last_bucket_are_kept(self) -> None:
        histogram = Histogram()
        histogram.record(60_000.0)

        assert histogram.overflow == 1
        assert histogram.max_ms == 60_000.0
        assert histogram.quantile_ms(0.99) == 60_000.0

    def test_the_buckets_are_ordered(self) -> None:
        assert list(LATENCY_BUCKETS_MS) == sorted(LATENCY_BUCKETS_MS)


class TestHttpPolicy:
    """Outbound clients share one pool and timeout policy."""

    def test_limits_come_from_settings(self) -> None:
        limits = build_limits(SETTINGS)

        assert limits.max_connections == SETTINGS.HTTP_MAX_CONNECTIONS
        assert limits.max_keepalive_connections <= SETTINGS.HTTP_MAX_CONNECTIONS

    def test_the_connect_timeout_is_bounded_separately(self) -> None:
        timeout = build_timeout(120.0, config=SETTINGS)

        assert timeout.read == 120.0
        assert timeout.connect is not None
        assert timeout.connect <= 10.0

    def test_a_client_is_built_with_the_shared_policy(self) -> None:
        client = build_client(base_url="https://example.dev", config=SETTINGS)

        assert isinstance(client, httpx.AsyncClient)
        assert str(client.base_url).startswith("https://example.dev")

    def test_the_policy_is_reportable(self) -> None:
        policy = describe_http_policy(SETTINGS)

        assert policy["max_connections"] == SETTINGS.HTTP_MAX_CONNECTIONS
        assert policy["connect_retries"] == SETTINGS.HTTP_CONNECT_RETRIES


class TestSettings:
    """The knobs the brief names are readable and sane."""

    @pytest.mark.parametrize(
        "name",
        [
            "CACHE_ENABLED",
            "CACHE_DEFAULT_TTL_SECONDS",
            "SEARCH_CACHE_TTL_SECONDS",
            "LOCATION_CACHE_TTL_SECONDS",
            "CHAT_CACHE_TTL_SECONDS",
            "RATE_LIMIT_ENABLED",
            "RATE_LIMIT_PER_MINUTE",
            "RATE_LIMIT_PER_HOUR",
            "HTTP_MAX_CONNECTIONS",
            "HTTP_TIMEOUT_SECONDS",
        ],
    )
    def test_every_documented_setting_exists(self, name: str) -> None:
        assert hasattr(SETTINGS, name)

    def test_the_short_env_names_are_accepted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`HTTP_TIMEOUT` and `MAX_HTTP_CONNECTIONS` are aliases, not typos."""
        from app.core.config import Settings

        monkeypatch.setenv("HTTP_TIMEOUT", "33")
        monkeypatch.setenv("MAX_HTTP_CONNECTIONS", "77")
        monkeypatch.setenv("CACHE_DEFAULT_TTL", "111")

        settings = Settings()

        assert settings.HTTP_TIMEOUT_SECONDS == 33
        assert settings.HTTP_MAX_CONNECTIONS == 77
        assert settings.CACHE_DEFAULT_TTL_SECONDS == 111

    def test_the_ai_allowance_is_tighter_than_the_general_one(self) -> None:
        assert SETTINGS.RATE_LIMIT_AI_PER_MINUTE < SETTINGS.RATE_LIMIT_PER_MINUTE
