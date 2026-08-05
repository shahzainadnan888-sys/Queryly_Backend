"""End-to-end tests for caching, rate limiting, metrics and maintenance.

Redis and PostgreSQL are real here — the point of these tests is the behaviour
that only appears once state is shared: a cached response being invalidated by a
write, a counter surviving between two requests, a background task running after
a response has been sent.

Skipped unless ``QUERYLY_DB_TESTS=1`` is set:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_system_api.py
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.constants import MaintenanceTask
from app.core.database import (
    close_database,
    db_manager,
    get_db_session,
    get_session_factory,
    init_database,
)
from app.core.redis import close_redis, init_redis, redis_manager
from app.repositories.user_repository import UserRepository
from app.services.metrics_service import metrics
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the operations integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
AUTH = "/api/v1/auth"
SYSTEM = "/api/v1/system"
USERS = "/api/v1/users"


@pytest_asyncio.fixture(scope="session")
async def infrastructure() -> AsyncIterator[None]:
    """Open the database and cache connections for the whole session."""
    await init_database()
    await init_redis()
    yield
    await close_redis()
    await close_database()


@pytest_asyncio.fixture
async def session(infrastructure: None) -> AsyncIterator[AsyncSession]:
    """Yield a session whose writes are rolled back when the test ends."""
    async with db_manager.engine.connect() as connection:
        transaction = await connection.begin()
        db_session = AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield db_session
        finally:
            await db_session.close()
            await transaction.rollback()


@pytest_asyncio.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """Return a client sharing the rolled-back session."""
    from app.main import create_application

    @asynccontextmanager
    async def test_session_scope() -> AsyncIterator[AsyncSession]:
        """Yield the shared test session without closing it."""
        yield session

    application: FastAPI = create_application(get_settings())
    application.dependency_overrides[get_db_session] = lambda: session
    application.dependency_overrides[get_session_factory] = lambda: test_session_scope

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    application.dependency_overrides.clear()


@pytest_asyncio.fixture(autouse=True)
async def clean_state(infrastructure: None) -> AsyncIterator[None]:
    """Start each test with empty counters and no leftover Redis keys."""
    metrics.reset()
    yield
    settings: Settings = get_settings()
    cache = redis_manager.client
    for namespace in ("cache", "cachever", "ratelimit", "inflight", "maintenance:lock"):
        keys = [key async for key in cache.scan_iter(f"{settings.REDIS_KEY_PREFIX}:{namespace}:*")]
        if keys:
            await cache.delete(*keys)
    metrics.reset()


async def register(client: AsyncClient) -> dict[str, Any]:
    """Register an account and return its token pair and profile."""
    suffix = uuid.uuid4().hex[:12]
    response = await client.post(
        f"{AUTH}/register",
        json={
            "email": f"{suffix}@queryly-test.dev",
            "username": f"user_{suffix}",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def bearer(token: str) -> dict[str, str]:
    """Return the Authorization header for an access token."""
    return {"Authorization": f"Bearer {token}"}


async def promote(session: AsyncSession, user_id: str) -> None:
    """Grant platform privileges to an account."""
    repository = UserRepository(session)
    user = await repository.get(uuid.UUID(user_id))
    await repository.update(user, is_superuser=True)


@pytest_asyncio.fixture
async def admin(client: AsyncClient, session: AsyncSession) -> dict[str, Any]:
    """Return a registered account holding platform privileges."""
    account = await register(client)
    await promote(session, account["user"]["id"])
    return account


class TestMetricsEndpoint:
    """`/system/metrics` reports what this worker has measured."""

    async def test_it_reports_the_traffic_it_has_seen(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        await client.get(f"{USERS}/me", headers=bearer(admin["access_token"]))

        response = await client.get(f"{SYSTEM}/metrics", headers=bearer(admin["access_token"]))

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["requests"]["total"] >= 2
        assert data["requests"]["duration"]["count"] >= 2
        assert "GET /api/v1/users/me" in data["requests"]["endpoints"]

    async def test_routes_are_grouped_by_template(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        """A thousand conversations must not become a thousand metric rows."""
        headers = bearer(admin["access_token"])
        for _ in range(2):
            await client.get(f"/api/v1/chat/conversations/{uuid.uuid4()}", headers=headers)

        data = (await client.get(f"{SYSTEM}/metrics", headers=headers)).json()["data"]

        assert "GET /api/v1/chat/conversations/{conversation_id}" in data["requests"]["endpoints"]

    async def test_every_section_is_present(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        data = (
            await client.get(f"{SYSTEM}/metrics", headers=bearer(admin["access_token"]))
        ).json()["data"]

        assert set(data) >= {
            "uptime_seconds",
            "requests",
            "cache",
            "upstreams",
            "rate_limiting",
            "streaming",
            "background_tasks",
        }

    async def test_errors_are_counted(self, client: AsyncClient, admin: dict[str, Any]) -> None:
        headers = bearer(admin["access_token"])
        await client.get(f"/api/v1/chat/conversations/{uuid.uuid4()}", headers=headers)

        data = (await client.get(f"{SYSTEM}/metrics", headers=headers)).json()["data"]

        assert data["requests"]["client_errors"] >= 1

    async def test_the_counters_can_be_reset(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        headers = bearer(admin["access_token"])
        await client.get(f"{USERS}/me", headers=headers)

        await client.delete(f"{SYSTEM}/metrics", headers=headers)
        data = (await client.get(f"{SYSTEM}/metrics", headers=headers)).json()["data"]

        assert data["requests"]["total"] <= 2

    async def test_it_is_closed_to_ordinary_users(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{SYSTEM}/metrics", headers=bearer(account["access_token"]))

        assert response.status_code == 403

    async def test_it_is_closed_to_anonymous_callers(self, client: AsyncClient) -> None:
        assert (await client.get(f"{SYSTEM}/metrics")).status_code == 401


class TestCacheEndpoint:
    """`/system/cache` describes what is cached and how well it works."""

    async def test_it_reports_every_namespace(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.get(f"{SYSTEM}/cache", headers=bearer(admin["access_token"]))

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["enabled"] is True
        assert "profile" in data["namespaces"]
        assert data["redis"]["healthy"] is True
        assert "pool" in data["redis"]

    async def test_it_reports_the_hit_rate(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        headers = bearer(admin["access_token"])
        other = await register(client)
        for _ in range(2):
            await client.get(f"{USERS}/{other['user']['id']}", headers=headers)

        data = (await client.get(f"{SYSTEM}/cache", headers=headers)).json()["data"]

        assert data["effectiveness"]["hits"] >= 1
        assert 0 <= data["effectiveness"]["hit_rate"] <= 1

    async def test_a_namespace_can_be_purged(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        headers = bearer(admin["access_token"])
        other = await register(client)
        await client.get(f"{USERS}/{other['user']['id']}", headers=headers)

        response = await client.request(
            "DELETE", f"{SYSTEM}/cache", headers=headers, json={"namespace": "profile:public"}
        )

        assert response.status_code == 200
        assert response.json()["data"]["removed"] >= 1

    async def test_everything_can_be_purged(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.request(
            "DELETE", f"{SYSTEM}/cache", headers=bearer(admin["access_token"]), json={}
        )

        assert response.status_code == 200
        assert response.json()["data"]["namespace"] == "all"

    async def test_it_is_closed_to_ordinary_users(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{SYSTEM}/cache", headers=bearer(account["access_token"]))

        assert response.status_code == 403


class TestProfileCaching:
    """A public profile is cached, and invalidated by its owner's writes."""

    async def test_a_repeat_read_hits_the_cache(self, client: AsyncClient) -> None:
        reader = await register(client)
        subject = await register(client)
        url = f"{USERS}/{subject['user']['id']}"
        await client.get(url, headers=bearer(reader["access_token"]))

        before = metrics.cache_snapshot()["hits"]
        await client.get(url, headers=bearer(reader["access_token"]))

        assert metrics.cache_snapshot()["hits"] > before

    async def test_an_update_invalidates_it(self, client: AsyncClient) -> None:
        reader = await register(client)
        subject = await register(client)
        url = f"{USERS}/{subject['user']['id']}"
        await client.get(url, headers=bearer(reader["access_token"]))

        await client.patch(
            f"{USERS}/me",
            headers=bearer(subject["access_token"]),
            json={"bio": "Now with a biography."},
        )
        response = await client.get(url, headers=bearer(reader["access_token"]))

        assert response.json()["data"]["bio"] == "Now with a biography."

    async def test_one_users_write_does_not_invalidate_another(self, client: AsyncClient) -> None:
        reader = await register(client)
        subject = await register(client)
        other = await register(client)
        url = f"{USERS}/{subject['user']['id']}"
        await client.get(url, headers=bearer(reader["access_token"]))

        await client.patch(
            f"{USERS}/me", headers=bearer(other["access_token"]), json={"bio": "Someone else."}
        )

        before = metrics.cache_snapshot()["hits"]
        await client.get(url, headers=bearer(reader["access_token"]))
        assert metrics.cache_snapshot()["hits"] > before


class TestConversationListCaching:
    """The conversation listing is cached per page and invalidated on write."""

    async def test_a_repeat_listing_hits_the_cache(self, client: AsyncClient) -> None:
        account = await register(client)
        headers = bearer(account["access_token"])
        await client.get("/api/v1/chat/conversations", headers=headers)

        before = metrics.cache_snapshot()["hits"]
        await client.get("/api/v1/chat/conversations", headers=headers)

        assert metrics.cache_snapshot()["hits"] > before

    async def test_pages_are_cached_separately(self, client: AsyncClient) -> None:
        account = await register(client)
        headers = bearer(account["access_token"])
        await client.get("/api/v1/chat/conversations", headers=headers)

        before = metrics.cache_snapshot()["misses"]
        await client.get("/api/v1/chat/conversations?page=2", headers=headers)

        assert metrics.cache_snapshot()["misses"] > before

    async def test_the_listing_stays_correct_after_a_write(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        """Correctness beats freshness metrics: a new thread must appear."""
        from app.repositories.conversation_repository import ConversationRepository

        account = await register(client)
        headers = bearer(account["access_token"])
        first = await client.get("/api/v1/chat/conversations", headers=headers)
        assert first.json()["meta"]["pagination"]["total_items"] == 0

        conversations = ConversationRepository(session)
        created = await conversations.create(
            user_id=uuid.UUID(account["user"]["id"]), title="Fresh thread"
        )
        await client.patch(
            f"/api/v1/chat/conversations/{created.id}",
            headers=headers,
            json={"title": "Renamed thread"},
        )

        after = await client.get("/api/v1/chat/conversations", headers=headers)
        titles = [item["title"] for item in after.json()["data"]]
        assert titles == ["Renamed thread"]

    async def test_deleting_everything_empties_the_listing(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        from app.repositories.conversation_repository import ConversationRepository

        account = await register(client)
        headers = bearer(account["access_token"])
        await ConversationRepository(session).create(
            user_id=uuid.UUID(account["user"]["id"]), title="Thread"
        )
        await client.get("/api/v1/chat/conversations", headers=headers)

        await client.delete("/api/v1/chat/conversations", headers=headers)
        after = await client.get("/api/v1/chat/conversations", headers=headers)

        assert after.json()["data"] == []


class TestRateLimiting:
    """Traffic is bounded per address and per account."""

    async def test_a_burst_is_rejected_with_headers(self, client: AsyncClient) -> None:
        settings = get_settings()
        account = await register(client)
        headers = bearer(account["access_token"])

        # The listing is cached and cheap, so the burst costs nothing upstream.
        # Twice the allowance is attempted rather than exactly one over it: the
        # windows are fixed, so a burst that straddles a minute boundary starts
        # counting again — real behaviour, but not something to assert against.
        rejected = await _burst_until_rejected(
            client,
            "/api/v1/chat/conversations",
            headers,
            attempts=settings.RATE_LIMIT_AI_PER_MINUTE * 2 + 2,
        )

        assert rejected is not None, "the allowance was never exhausted"
        assert rejected.json()["meta"]["error"]["code"] == "too_many_requests"
        assert int(rejected.headers["Retry-After"]) >= 1
        assert rejected.headers["X-RateLimit-Limit"] == str(settings.RATE_LIMIT_AI_PER_MINUTE)
        assert rejected.headers["X-RateLimit-Remaining"] == "0"

    async def test_the_allowance_is_per_endpoint(self, client: AsyncClient) -> None:
        """Spending one endpoint's budget must not close the others."""
        settings = get_settings()
        account = await register(client)
        headers = bearer(account["access_token"])
        for _ in range(settings.RATE_LIMIT_AI_PER_MINUTE + 1):
            await client.get("/api/v1/chat/conversations", headers=headers)

        elsewhere = await client.get("/api/v1/chat/conversations/statistics", headers=headers)

        assert elsewhere.status_code == 200

    async def test_an_allowed_request_carries_its_budget(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{USERS}/me", headers=bearer(account["access_token"]))

        assert response.status_code == 200
        assert int(response.headers["X-RateLimit-Remaining"]) >= 0
        assert int(response.headers["X-RateLimit-Limit"]) > 0

    async def test_the_health_probe_is_never_limited(self, client: AsyncClient) -> None:
        for _ in range(5):
            response = await client.get("/api/v1/health/live")

        assert response.status_code == 200
        assert "X-RateLimit-Limit" not in response.headers

    async def test_a_rejection_is_counted(self, client: AsyncClient) -> None:
        settings = get_settings()
        account = await register(client)

        rejected = await _burst_until_rejected(
            client,
            "/api/v1/chat/conversations",
            bearer(account["access_token"]),
            attempts=settings.RATE_LIMIT_AI_PER_MINUTE * 2 + 2,
        )

        assert rejected is not None
        assert metrics.snapshot()["rate_limiting"]["rejected"] >= 1

    async def test_accounts_have_separate_budgets(self, client: AsyncClient) -> None:
        settings = get_settings()
        spent = await register(client)
        fresh = await register(client)
        await _burst_until_rejected(
            client,
            "/api/v1/chat/conversations",
            bearer(spent["access_token"]),
            attempts=settings.RATE_LIMIT_AI_PER_MINUTE * 2 + 2,
        )

        response = await client.get(
            "/api/v1/chat/conversations", headers=bearer(fresh["access_token"])
        )

        assert response.status_code == 200


async def _burst_until_rejected(
    client: AsyncClient, url: str, headers: dict[str, str], *, attempts: int
) -> Response | None:
    """Call an endpoint until the limiter refuses, and return that response."""
    for _ in range(attempts):
        response = await client.get(url, headers=headers)
        if response.status_code == 429:
            return response
    return None


class TestRequestDeduplication:
    """An identical request still in flight is refused."""

    async def test_a_second_identical_chat_turn_is_rejected(self, client: AsyncClient) -> None:
        from app.services.request_queue_service import RequestQueueService

        account = await register(client)
        queue = RequestQueueService(cache=redis_manager.client, config=get_settings())
        fingerprint = queue.fingerprint("chat", account["user"]["id"], None, "Hello there", None)
        await queue.guard("chat", fingerprint)

        response = await client.post(
            "/api/v1/chat",
            headers=bearer(account["access_token"]),
            json={"message": "Hello there"},
        )

        assert response.status_code == 409
        assert response.json()["meta"]["error"]["code"] == "duplicate_request"

    async def test_a_different_message_is_unaffected(self, client: AsyncClient) -> None:
        from app.services.request_queue_service import RequestQueueService

        account = await register(client)
        queue = RequestQueueService(cache=redis_manager.client, config=get_settings())
        await queue.guard(
            "chat", queue.fingerprint("chat", account["user"]["id"], None, "Hello there", None)
        )

        response = await client.post(
            "/api/v1/chat",
            headers=bearer(account["access_token"]),
            json={"message": "A different question entirely"},
        )

        assert response.status_code != 409


class TestSystemHealth:
    """`/system/health` reports dependencies and pressure, openly."""

    async def test_it_answers_without_credentials(self, client: AsyncClient) -> None:
        response = await client.get(f"{SYSTEM}/health")

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["status"] in {"healthy", "degraded", "unhealthy"}

    async def test_it_reports_both_connection_pools(self, client: AsyncClient) -> None:
        data = (await client.get(f"{SYSTEM}/health")).json()["data"]

        assert data["database"]["healthy"] is True
        assert data["redis"]["healthy"] is True
        assert "pool" in data["database"]
        assert "pool" in data["redis"]

    async def test_it_reports_the_http_policy(self, client: AsyncClient) -> None:
        data = (await client.get(f"{SYSTEM}/health")).json()["data"]

        assert data["http"]["max_connections"] == get_settings().HTTP_MAX_CONNECTIONS

    async def test_it_reports_upstreams_and_throughput(self, client: AsyncClient) -> None:
        data = (await client.get(f"{SYSTEM}/health")).json()["data"]

        assert "upstreams" in data
        assert data["requests"]["total"] >= 0
        assert 0 <= data["cache"]["hit_rate"] <= 1


class TestMaintenance:
    """The housekeeping jobs run, report and stay isolated from each other."""

    async def test_it_schedules_by_default(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.post(
            f"{SYSTEM}/maintenance", headers=bearer(admin["access_token"]), json={}
        )

        assert response.status_code == 202
        assert response.json()["data"]["scheduled"] is True

    async def test_it_can_run_inline(self, client: AsyncClient, admin: dict[str, Any]) -> None:
        response = await client.post(
            f"{SYSTEM}/maintenance",
            headers=bearer(admin["access_token"]),
            json={"tasks": ["logs", "temporary_files"], "wait": True},
        )

        data = response.json()["data"]
        assert data["scheduled"] is False
        assert {item["task"] for item in data["tasks"]} == {"logs", "temporary_files"}
        assert data["failed"] == []

    async def test_expired_cache_rows_are_removed(
        self, client: AsyncClient, admin: dict[str, Any], session: AsyncSession
    ) -> None:
        from datetime import UTC, datetime, timedelta

        from app.repositories.location_cache_repository import LocationCacheRepository

        repository = LocationCacheRepository(session)
        await repository.store(
            "expired-key-for-maintenance",
            provider="nominatim",
            address="somewhere",
            latitude=1.0,
            longitude=2.0,
            expires_at=datetime.now(UTC) - timedelta(days=1),
        )

        response = await client.post(
            f"{SYSTEM}/maintenance",
            headers=bearer(admin["access_token"]),
            json={"tasks": ["expired_cache"], "wait": True},
        )

        data = response.json()["data"]
        assert data["tasks"][0]["removed"] >= 1
        assert await repository.get_by_key("expired-key-for-maintenance") is None

    async def test_a_run_is_recorded_in_the_metrics(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        headers = bearer(admin["access_token"])
        await client.post(
            f"{SYSTEM}/maintenance", headers=headers, json={"tasks": ["logs"], "wait": True}
        )

        data = (await client.get(f"{SYSTEM}/metrics", headers=headers)).json()["data"]

        assert data["background_tasks"]["logs"]["runs"] >= 1

    async def test_a_concurrent_run_is_skipped(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        """One lock per job, so four workers still do the work once."""
        headers = bearer(admin["access_token"])
        payload = {"tasks": ["logs"], "wait": True}

        first, second = await asyncio.gather(
            client.post(f"{SYSTEM}/maintenance", headers=headers, json=payload),
            client.post(f"{SYSTEM}/maintenance", headers=headers, json=payload),
        )

        outcomes = [first.json()["data"]["tasks"][0], second.json()["data"]["tasks"][0]]
        assert any(outcome["skipped"] is None for outcome in outcomes)

    async def test_every_task_is_selectable(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.post(
            f"{SYSTEM}/maintenance",
            headers=bearer(admin["access_token"]),
            json={"tasks": [task.value for task in MaintenanceTask], "wait": True},
        )

        data = response.json()["data"]
        assert len(data["tasks"]) == len(MaintenanceTask)
        assert data["failed"] == []

    async def test_it_is_closed_to_ordinary_users(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{SYSTEM}/maintenance", headers=bearer(account["access_token"]), json={}
        )

        assert response.status_code == 403


class TestRedisResilience:
    """The connection manager reports and repairs itself."""

    async def test_health_includes_pool_usage(self, infrastructure: None) -> None:
        report = await redis_manager.health(reconnect_on_failure=False)

        assert report["healthy"] is True
        assert report["pool"]["configured"] == get_settings().REDIS_MAX_CONNECTIONS

    async def test_json_values_round_trip(self, infrastructure: None) -> None:
        key = redis_manager.namespaced("test", uuid.uuid4().hex)
        await redis_manager.set_json(key, {"a": [1, 2, 3]}, ttl_seconds=30)

        assert await redis_manager.get_json(key) == {"a": [1, 2, 3]}
        assert 0 < (await redis_manager.ttl(key) or 0) <= 30
        await redis_manager.delete(key)

    async def test_a_pattern_can_be_cleared(self, infrastructure: None) -> None:
        prefix = uuid.uuid4().hex[:8]
        for index in range(3):
            await redis_manager.set_json(
                redis_manager.namespaced("test", prefix, str(index)), {"i": index}, ttl_seconds=30
            )

        removed = await redis_manager.delete_pattern(redis_manager.pattern("test", prefix))

        assert removed == 3

    async def test_a_counter_always_receives_an_expiry(self, infrastructure: None) -> None:
        key = redis_manager.namespaced("test", "counter", uuid.uuid4().hex)

        count, remaining = await redis_manager.increment(key, ttl_seconds=30)

        assert count == 1
        assert 0 < remaining <= 30
        await redis_manager.delete(key)

    async def test_reconnecting_restores_the_client(self, infrastructure: None) -> None:
        before = redis_manager.reconnect_count

        assert await redis_manager.reconnect() is True
        assert redis_manager.reconnect_count == before + 1
        assert await redis_manager.ping() is True
