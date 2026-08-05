"""End-to-end tests for favourites, the dashboard, administration and history.

PostgreSQL and Redis are real: these features are about state that survives a
request — a bookmark that stays saved, a conversation that stays archived, an
account an administrator disabled — and a stubbed store would prove none of it.

Skipped unless ``QUERYLY_DB_TESTS=1`` is set:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_platform_api.py
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import SearchType
from app.core.config import Settings, get_settings
from app.core.database import (
    close_database,
    db_manager,
    get_db_session,
    get_session_factory,
    init_database,
)
from app.core.redis import close_redis, init_redis, redis_manager
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.search_history_repository import SearchHistoryRepository
from app.repositories.user_repository import UserRepository
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the platform integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
AUTH = "/api/v1/auth"
FAVORITES = "/api/v1/favorites"
DASHBOARD = "/api/v1/dashboard"
ADMIN = "/api/v1/admin"
CHAT = "/api/v1/chat"
SEARCH = "/api/v1/search"
HEALTH = "/api/v1/health"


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
async def clean_cache(infrastructure: None) -> AsyncIterator[None]:
    """Remove the Redis keys a test wrote."""
    yield
    settings: Settings = get_settings()
    cache = redis_manager.client
    for namespace in ("cache", "cachever", "ratelimit", "inflight"):
        keys = [key async for key in cache.scan_iter(f"{settings.REDIS_KEY_PREFIX}:{namespace}:*")]
        if keys:
            await cache.delete(*keys)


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


async def save(client: AsyncClient, token: str, **payload: Any) -> dict[str, Any]:
    """Save a favourite and return the stored bookmark."""
    body = {"title": "Ali Plumbing", "type": "business", "external_id": "node/1", **payload}
    response = await client.post(FAVORITES, headers=bearer(token), json=body)
    assert response.status_code == 201, response.text
    return response.json()["data"]


class TestFavorites:
    """Saving, listing, searching and removing bookmarks."""

    async def test_a_bookmark_is_saved(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await save(
            client,
            account["access_token"],
            metadata={"latitude": 24.86, "phone": "+92 300 1234567"},
        )

        assert data["title"] == "Ali Plumbing"
        assert data["type"] == "business"
        assert data["metadata"]["phone"] == "+92 300 1234567"

    async def test_saving_the_same_entity_twice_refreshes_it(self, client: AsyncClient) -> None:
        """A place whose phone number changed should update, not conflict."""
        account = await register(client)
        first = await save(client, account["access_token"])

        second = await save(
            client, account["access_token"], title="Ali Plumbing & Sons", metadata={"phone": "new"}
        )

        assert second["id"] == first["id"]
        assert second["title"] == "Ali Plumbing & Sons"

    @pytest.mark.parametrize(
        "favorite_type",
        ["business", "place", "property", "hotel", "restaurant", "conversation", "search"],
    )
    async def test_every_category_can_be_saved(
        self, client: AsyncClient, favorite_type: str
    ) -> None:
        account = await register(client)

        data = await save(
            client,
            account["access_token"],
            type=favorite_type,
            external_id=f"{favorite_type}/1",
        )

        assert data["type"] == favorite_type

    async def test_bookmarks_are_listed_newest_first(self, client: AsyncClient) -> None:
        account = await register(client)
        for index in range(3):
            await save(client, account["access_token"], external_id=f"node/{index}")

        response = await client.get(FAVORITES, headers=bearer(account["access_token"]))

        body = assert_envelope(response.json())
        assert body["meta"]["pagination"]["total_items"] == 3

    async def test_a_listing_can_be_filtered_by_category(self, client: AsyncClient) -> None:
        account = await register(client)
        await save(client, account["access_token"], type="hotel", external_id="hotel/1")
        await save(client, account["access_token"], type="restaurant", external_id="rest/1")

        response = await client.get(
            FAVORITES, headers=bearer(account["access_token"]), params={"type": "hotel"}
        )

        data = response.json()["data"]
        assert [item["type"] for item in data] == ["hotel"]

    async def test_bookmarks_are_searchable(self, client: AsyncClient) -> None:
        account = await register(client)
        await save(client, account["access_token"], title="Ali Plumbing", external_id="a/1")
        await save(client, account["access_token"], title="City Pipes", external_id="b/1")

        response = await client.get(
            FAVORITES, headers=bearer(account["access_token"]), params={"q": "pipes"}
        )

        assert [item["title"] for item in response.json()["data"]] == ["City Pipes"]

    async def test_categories_are_counted(self, client: AsyncClient) -> None:
        account = await register(client)
        await save(client, account["access_token"], type="hotel", external_id="h/1")
        await save(client, account["access_token"], type="hotel", external_id="h/2")
        await save(client, account["access_token"], type="restaurant", external_id="r/1")

        response = await client.get(
            f"{FAVORITES}/categories", headers=bearer(account["access_token"])
        )

        data = response.json()["data"]
        assert data["total"] == 3
        assert data["categories"][0] == {"type": "hotel", "label": "hotel", "count": 2}

    async def test_a_bookmark_can_be_edited(self, client: AsyncClient) -> None:
        account = await register(client)
        favorite = await save(client, account["access_token"])

        response = await client.patch(
            f"{FAVORITES}/{favorite['id']}",
            headers=bearer(account["access_token"]),
            json={"title": "Renamed"},
        )

        assert response.json()["data"]["title"] == "Renamed"

    async def test_a_bookmark_can_be_removed(self, client: AsyncClient) -> None:
        account = await register(client)
        favorite = await save(client, account["access_token"])

        await client.delete(
            f"{FAVORITES}/{favorite['id']}", headers=bearer(account["access_token"])
        )
        listing = await client.get(FAVORITES, headers=bearer(account["access_token"]))

        assert listing.json()["data"] == []

    async def test_un_starring_works_by_provider_id(self, client: AsyncClient) -> None:
        """A client that rendered a place knows the provider id, not ours."""
        account = await register(client)
        await save(client, account["access_token"], external_id="node/42")

        response = await client.delete(
            FAVORITES,
            headers=bearer(account["access_token"]),
            params={"type": "business", "external_id": "node/42"},
        )

        assert response.status_code == 200
        assert response.json()["data"]["deleted"] == 1

    async def test_everything_can_be_cleared(self, client: AsyncClient) -> None:
        account = await register(client)
        for index in range(3):
            await save(client, account["access_token"], external_id=f"node/{index}")

        response = await client.delete(FAVORITES, headers=bearer(account["access_token"]))

        assert response.json()["data"]["deleted"] == 3

    async def test_bookmarks_are_private(self, client: AsyncClient) -> None:
        owner = await register(client)
        favorite = await save(client, owner["access_token"])
        other = await register(client)

        response = await client.get(
            f"{FAVORITES}/{favorite['id']}", headers=bearer(other["access_token"])
        )

        assert response.status_code == 404

    async def test_saved_markup_is_cleaned(self, client: AsyncClient) -> None:
        """Nothing executable is stored on the way in."""
        account = await register(client)

        data = await save(
            client,
            account["access_token"],
            title="<script>alert(1)</script>Ali Plumbing",
            metadata={"note": "<iframe src='x'></iframe>ok"},
        )

        assert "script" not in data["title"].lower()
        assert data["title"].endswith("Ali Plumbing")
        assert "iframe" not in data["metadata"]["note"].lower()

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        assert (await client.get(FAVORITES)).status_code == 401


class TestConversationState:
    """Pinning, archiving and restoring threads."""

    async def _conversation(self, session: AsyncSession, user_id: str) -> uuid.UUID:
        """Create a conversation directly, without paying for a completion."""
        conversation = await ConversationRepository(session).create(
            user_id=uuid.UUID(user_id), title="Thread"
        )
        return conversation.id

    async def test_a_thread_can_be_archived(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        conversation_id = await self._conversation(session, account["user"]["id"])

        response = await client.post(
            f"{CHAT}/conversations/{conversation_id}/archive",
            headers=bearer(account["access_token"]),
        )

        data = response.json()["data"]
        assert data["is_archived"] is True
        assert data["archived_at"] is not None

    async def test_archived_threads_leave_the_default_listing(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        headers = bearer(account["access_token"])
        conversation_id = await self._conversation(session, account["user"]["id"])
        await client.post(f"{CHAT}/conversations/{conversation_id}/archive", headers=headers)

        default = await client.get(f"{CHAT}/conversations", headers=headers)
        archived = await client.get(
            f"{CHAT}/conversations", headers=headers, params={"archived": True}
        )

        assert default.json()["data"] == []
        assert len(archived.json()["data"]) == 1

    async def test_a_thread_can_be_restored(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        headers = bearer(account["access_token"])
        conversation_id = await self._conversation(session, account["user"]["id"])
        await client.post(f"{CHAT}/conversations/{conversation_id}/archive", headers=headers)

        response = await client.post(
            f"{CHAT}/conversations/{conversation_id}/restore", headers=headers
        )

        assert response.json()["data"]["is_archived"] is False
        assert response.json()["data"]["archived_at"] is None

    async def test_a_thread_can_be_pinned(self, client: AsyncClient, session: AsyncSession) -> None:
        account = await register(client)
        conversation_id = await self._conversation(session, account["user"]["id"])

        response = await client.put(
            f"{CHAT}/conversations/{conversation_id}/pin",
            headers=bearer(account["access_token"]),
            json={"pinned": True},
        )

        assert response.json()["data"]["is_pinned"] is True

    async def test_pinned_threads_sort_first(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        headers = bearer(account["access_token"])
        first = await self._conversation(session, account["user"]["id"])
        await self._conversation(session, account["user"]["id"])
        await client.put(
            f"{CHAT}/conversations/{first}/pin", headers=headers, json={"pinned": True}
        )

        listing = await client.get(f"{CHAT}/conversations", headers=headers)

        assert listing.json()["data"][0]["id"] == str(first)

    async def test_archiving_unpins(self, client: AsyncClient, session: AsyncSession) -> None:
        """A hidden thread pinned to the top of a list nobody sees is nonsense."""
        account = await register(client)
        headers = bearer(account["access_token"])
        conversation_id = await self._conversation(session, account["user"]["id"])
        await client.put(
            f"{CHAT}/conversations/{conversation_id}/pin", headers=headers, json={"pinned": True}
        )

        response = await client.post(
            f"{CHAT}/conversations/{conversation_id}/archive", headers=headers
        )

        assert response.json()["data"]["is_pinned"] is False

    async def test_statistics_report_the_state(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        headers = bearer(account["access_token"])
        conversation_id = await self._conversation(session, account["user"]["id"])
        await client.post(f"{CHAT}/conversations/{conversation_id}/archive", headers=headers)

        response = await client.get(f"{CHAT}/conversations/statistics", headers=headers)

        data = response.json()["data"]
        assert data["conversations"] == 1
        assert data["archived"] == 1

    async def test_another_users_thread_is_not_reachable(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        owner = await register(client)
        conversation_id = await self._conversation(session, owner["user"]["id"])
        other = await register(client)

        response = await client.post(
            f"{CHAT}/conversations/{conversation_id}/archive",
            headers=bearer(other["access_token"]),
        )

        assert response.status_code == 404


class TestSearchHistory:
    """Filtering and deleting recorded searches."""

    async def _record(
        self, session: AsyncSession, user_id: str, *, search_type: SearchType, query: str
    ) -> uuid.UUID:
        """Record one history entry directly."""
        entry = await SearchHistoryRepository(session).record_web_search(
            uuid.UUID(user_id),
            query=query,
            search_type=search_type,
            provider="tavily" if search_type is not SearchType.MAP else "overpass",
            result_count=3,
            duration_ms=120,
            cached=False,
        )
        return entry.id

    async def test_web_history_excludes_map_searches(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        await self._record(
            session, account["user"]["id"], search_type=SearchType.WEB, query="fastapi"
        )
        await self._record(
            session, account["user"]["id"], search_type=SearchType.MAP, query="plumber"
        )

        response = await client.get(f"{SEARCH}/history", headers=bearer(account["access_token"]))

        queries = [entry["query"] for entry in response.json()["data"]]
        assert queries == ["fastapi"]

    async def test_history_can_be_filtered_by_provider(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        await self._record(
            session, account["user"]["id"], search_type=SearchType.WEB, query="fastapi"
        )

        response = await client.get(
            f"{SEARCH}/history",
            headers=bearer(account["access_token"]),
            params={"provider": "nobody"},
        )

        assert response.json()["data"] == []

    async def test_history_can_be_filtered_by_cache_flag(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        await self._record(
            session, account["user"]["id"], search_type=SearchType.WEB, query="fastapi"
        )

        cached = await client.get(
            f"{SEARCH}/history", headers=bearer(account["access_token"]), params={"cached": True}
        )
        uncached = await client.get(
            f"{SEARCH}/history", headers=bearer(account["access_token"]), params={"cached": False}
        )

        assert cached.json()["data"] == []
        assert len(uncached.json()["data"]) == 1

    async def test_one_entry_can_be_deleted(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        entry_id = await self._record(
            session, account["user"]["id"], search_type=SearchType.WEB, query="fastapi"
        )

        response = await client.delete(
            f"{SEARCH}/history/{entry_id}", headers=bearer(account["access_token"])
        )
        remaining = await client.get(f"{SEARCH}/history", headers=bearer(account["access_token"]))

        assert response.status_code == 200
        assert remaining.json()["data"] == []

    async def test_a_map_entry_cannot_be_deleted_through_the_web_endpoint(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        """The two histories are separate lists; so are their delete paths."""
        account = await register(client)
        entry_id = await self._record(
            session, account["user"]["id"], search_type=SearchType.MAP, query="plumber"
        )

        response = await client.delete(
            f"{SEARCH}/history/{entry_id}", headers=bearer(account["access_token"])
        )

        assert response.status_code == 404

    async def test_another_users_entry_is_not_deletable(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        owner = await register(client)
        entry_id = await self._record(
            session, owner["user"]["id"], search_type=SearchType.WEB, query="fastapi"
        )
        other = await register(client)

        response = await client.delete(
            f"{SEARCH}/history/{entry_id}", headers=bearer(other["access_token"])
        )

        assert response.status_code == 404


class TestDashboard:
    """One request answering what the user has been doing."""

    async def test_a_new_account_gets_an_empty_summary(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(DASHBOARD, headers=bearer(account["access_token"]))

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["chats"]["total"] == 0
        assert data["searches"]["total"] == 0
        assert data["favorites"]["total"] == 0
        assert data["recent_activity"] == []

    async def test_it_counts_what_the_user_owns(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        await ConversationRepository(session).create(
            user_id=uuid.UUID(account["user"]["id"]), title="Thread"
        )
        await SearchHistoryRepository(session).record_web_search(
            uuid.UUID(account["user"]["id"]),
            query="fastapi",
            search_type=SearchType.WEB,
            provider="tavily",
            result_count=3,
            duration_ms=100,
            cached=True,
        )
        await save(client, account["access_token"])

        data = (await client.get(DASHBOARD, headers=bearer(account["access_token"]))).json()["data"]

        assert data["chats"]["total"] == 1
        assert data["searches"]["total"] == 1
        assert data["searches"]["cached"] == 1
        assert data["searches"]["cache_hit_rate"] == 1.0
        assert data["favorites"]["total"] == 1

    async def test_recent_activity_merges_both_sources(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        await ConversationRepository(session).create(
            user_id=uuid.UUID(account["user"]["id"]), title="Thread"
        )
        await SearchHistoryRepository(session).record_web_search(
            uuid.UUID(account["user"]["id"]),
            query="fastapi",
            search_type=SearchType.WEB,
            provider="tavily",
            result_count=1,
            duration_ms=10,
            cached=False,
        )

        data = (await client.get(DASHBOARD, headers=bearer(account["access_token"]))).json()["data"]

        assert {entry["kind"] for entry in data["recent_activity"]} == {"conversation", "search"}

    async def test_it_is_private(self, client: AsyncClient, session: AsyncSession) -> None:
        owner = await register(client)
        await ConversationRepository(session).create(
            user_id=uuid.UUID(owner["user"]["id"]), title="Thread"
        )
        other = await register(client)

        data = (await client.get(DASHBOARD, headers=bearer(other["access_token"]))).json()["data"]

        assert data["chats"]["total"] == 0

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        assert (await client.get(DASHBOARD)).status_code == 401


class TestAdministration:
    """Moderating accounts and reading platform statistics."""

    async def test_accounts_are_listed(self, client: AsyncClient, admin: dict[str, Any]) -> None:
        await register(client)

        response = await client.get(f"{ADMIN}/users", headers=bearer(admin["access_token"]))

        assert response.status_code == 200
        assert response.json()["meta"]["pagination"]["total_items"] >= 2

    async def test_accounts_are_searchable(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        target = await register(client)

        response = await client.get(
            f"{ADMIN}/users",
            headers=bearer(admin["access_token"]),
            params={"q": target["user"]["username"]},
        )

        assert [item["id"] for item in response.json()["data"]] == [target["user"]["id"]]

    async def test_an_account_can_be_inspected(
        self, client: AsyncClient, admin: dict[str, Any], session: AsyncSession
    ) -> None:
        target = await register(client)
        await ConversationRepository(session).create(
            user_id=uuid.UUID(target["user"]["id"]), title="Thread"
        )

        response = await client.get(
            f"{ADMIN}/users/{target['user']['id']}", headers=bearer(admin["access_token"])
        )

        data = response.json()["data"]
        assert data["conversations"] == 1
        assert data["is_active"] is True

    async def test_an_account_can_be_disabled_and_enabled(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        target = await register(client)
        headers = bearer(admin["access_token"])

        disabled = await client.post(
            f"{ADMIN}/users/{target['user']['id']}/disable", headers=headers
        )
        enabled = await client.post(f"{ADMIN}/users/{target['user']['id']}/enable", headers=headers)

        assert disabled.json()["data"]["user"]["is_active"] is False
        assert enabled.json()["data"]["user"]["is_active"] is True

    async def test_a_disabled_account_loses_access(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        """Every endpoint requiring an *active* account refuses a suspended one.

        Reading one's own profile deliberately still works — that is how a
        suspended user finds out — so the check uses an endpoint that does
        require an active account.
        """
        target = await register(client)
        await client.post(
            f"{ADMIN}/users/{target['user']['id']}/disable", headers=bearer(admin["access_token"])
        )

        response = await client.get(DASHBOARD, headers=bearer(target["access_token"]))

        assert response.status_code == 403
        assert response.json()["meta"]["error"]["code"] == "inactive_user"

    async def test_closing_an_account_keeps_its_data(
        self, client: AsyncClient, admin: dict[str, Any], session: AsyncSession
    ) -> None:
        """Closing is a flag, not a delete: a mistaken click must be undoable."""
        target = await register(client)
        await ConversationRepository(session).create(
            user_id=uuid.UUID(target["user"]["id"]), title="Thread"
        )

        closed = await client.delete(
            f"{ADMIN}/users/{target['user']['id']}", headers=bearer(admin["access_token"])
        )
        detail = await client.get(
            f"{ADMIN}/users/{target['user']['id']}", headers=bearer(admin["access_token"])
        )

        assert closed.json()["data"]["user"]["is_deleted"] is True
        assert detail.json()["data"]["conversations"] == 1

    async def test_an_administrator_cannot_disable_themselves(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.post(
            f"{ADMIN}/users/{admin['user']['id']}/disable", headers=bearer(admin["access_token"])
        )

        assert response.status_code == 403

    async def test_an_administrator_cannot_close_their_own_account(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.delete(
            f"{ADMIN}/users/{admin['user']['id']}", headers=bearer(admin["access_token"])
        )

        assert response.status_code == 403

    async def test_account_statistics_are_reported(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.get(
            f"{ADMIN}/users/statistics", headers=bearer(admin["access_token"])
        )

        data = response.json()["data"]
        assert data["total"] >= 1
        assert data["superusers"] >= 1

    async def test_platform_statistics_are_reported(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.get(f"{ADMIN}/statistics", headers=bearer(admin["access_token"]))

        data = response.json()["data"]
        assert data["users"]["total"] >= 1
        assert data["requests"] >= 1
        assert "hit_rate" in data["cache"]

    async def test_database_statistics_are_reported(
        self, client: AsyncClient, admin: dict[str, Any]
    ) -> None:
        response = await client.get(
            f"{ADMIN}/statistics/database", headers=bearer(admin["access_token"])
        )

        data = response.json()["data"]
        assert data["healthy"] is True
        assert "users" in data["tables"]

    @pytest.mark.parametrize("path", ["/statistics/cache", "/statistics/redis"])
    async def test_infrastructure_statistics_are_reported(
        self, client: AsyncClient, admin: dict[str, Any], path: str
    ) -> None:
        response = await client.get(f"{ADMIN}{path}", headers=bearer(admin["access_token"]))

        assert response.status_code == 200
        assert response.json()["data"]

    @pytest.mark.parametrize(
        "path",
        ["/users", "/users/statistics", "/statistics", "/statistics/database"],
    )
    async def test_every_route_is_closed_to_ordinary_users(
        self, client: AsyncClient, path: str
    ) -> None:
        account = await register(client)

        response = await client.get(f"{ADMIN}{path}", headers=bearer(account["access_token"]))

        assert response.status_code == 403


class TestDependencyStatus:
    """The dependency report describes what this deployment can do."""

    async def test_it_answers_without_credentials(self, client: AsyncClient) -> None:
        response = await client.get(f"{HEALTH}/dependencies")

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["status"] in {"healthy", "degraded", "unhealthy"}

    async def test_the_datastores_are_required(self, client: AsyncClient) -> None:
        data = (await client.get(f"{HEALTH}/dependencies")).json()["data"]

        names = {item["name"] for item in data["required"]}
        assert names == {"database", "redis"}
        assert all(item["healthy"] for item in data["required"])

    async def test_the_providers_are_optional(self, client: AsyncClient) -> None:
        data = (await client.get(f"{HEALTH}/dependencies")).json()["data"]

        names = {item["name"] for item in data["optional"]}
        assert names == {"groq", "tavily", "nominatim", "overpass"}

    async def test_nothing_leaks_a_credential(self, client: AsyncClient) -> None:
        body = (await client.get(f"{HEALTH}/dependencies")).text.lower()

        assert "api_key" not in body
        assert "password" not in body
