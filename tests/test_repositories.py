"""Integration tests exercising every repository against PostgreSQL.

Each test runs inside a transaction that is rolled back afterwards, so the
suite never leaves rows behind. The module is skipped unless
``QUERYLY_DB_TESTS=1`` is set, because it needs a reachable database:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_repositories.py
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import CacheProvider, FavoriteType, MessageRole, SearchType
from app.core.database import close_database, db_manager, init_database
from app.core.exceptions import BadRequestError, NotFoundError
from app.models import User
from app.repositories.business_search_repository import BusinessSearchRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.favorite_repository import FavoriteRepository
from app.repositories.location_cache_repository import LocationCacheRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.search_history_repository import SearchHistoryRepository
from app.repositories.user_repository import UserRepository
from app.schemas.pagination import PaginationParams, SortOrder
from app.utils.datetime_utils import expires_in, utc_now

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the database integration tests.",
)

KARACHI = (24.8607, 67.0011)
LAHORE = (31.5204, 74.3587)


@pytest_asyncio.fixture(scope="session")
async def engine() -> AsyncIterator[None]:
    """Open the database engine once for the whole session."""
    await init_database()
    yield
    await close_database()


@pytest_asyncio.fixture
async def session(engine: None) -> AsyncIterator[AsyncSession]:
    """Yield a session whose work is rolled back when the test ends."""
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
async def user(session: AsyncSession) -> User:
    """Create a throwaway user owned by the current test."""
    suffix = uuid.uuid4().hex[:12]
    return await UserRepository(session).create(
        email=f"{suffix}@queryly.test",
        username=f"user_{suffix}",
        hashed_password="not-a-real-digest",
    )


def page_params(**overrides: object) -> PaginationParams:
    """Build pagination parameters with test-friendly defaults."""
    return PaginationParams(**{"page": 1, "page_size": 20, **overrides})  # type: ignore[arg-type]


class TestUserRepository:
    """Account lookups, uniqueness probes and lifecycle updates."""

    async def test_create_and_get(self, session: AsyncSession, user: User) -> None:
        repository = UserRepository(session)

        fetched = await repository.get(user.id)

        assert fetched is not None
        assert fetched.id == user.id
        assert fetched.is_active is True
        assert fetched.is_verified is False
        assert fetched.created_at is not None

    async def test_get_by_email_is_case_insensitive(
        self, session: AsyncSession, user: User
    ) -> None:
        repository = UserRepository(session)

        assert await repository.get_by_email(user.email.upper()) is not None

    async def test_get_by_identifier_accepts_both_forms(
        self, session: AsyncSession, user: User
    ) -> None:
        repository = UserRepository(session)

        assert (await repository.get_by_identifier(user.email)).id == user.id
        assert (await repository.get_by_identifier(user.username)).id == user.id

    async def test_uniqueness_probes(self, session: AsyncSession, user: User) -> None:
        repository = UserRepository(session)

        assert await repository.email_exists(user.email) is True
        assert await repository.email_exists(user.email, exclude_id=user.id) is False
        assert await repository.username_exists(user.username) is True
        assert await repository.username_exists("nobody-here-at-all") is False

    async def test_get_or_raise(self, session: AsyncSession) -> None:
        repository = UserRepository(session)

        with pytest.raises(NotFoundError):
            await repository.get_or_raise(uuid.uuid4())

    async def test_update_and_lifecycle_helpers(self, session: AsyncSession, user: User) -> None:
        repository = UserRepository(session)

        await repository.update(user, full_name="Mubashir Gul")
        await repository.set_verified(user)
        await repository.mark_logged_in(user)

        assert user.full_name == "Mubashir Gul"
        assert user.is_verified is True
        assert user.last_login is not None

    async def test_search_matches_partial_identity(self, session: AsyncSession, user: User) -> None:
        repository = UserRepository(session)

        page = await repository.search(user.username[:8], page_params())

        assert user.id in {found.id for found in page.items}

    async def test_delete(self, session: AsyncSession, user: User) -> None:
        repository = UserRepository(session)

        assert await repository.delete_by_id(user.id) is True
        assert await repository.get(user.id) is None
        assert await repository.delete_by_id(user.id) is False


class TestConversationRepository:
    """Thread ownership, listing and cascade behaviour."""

    async def test_list_is_scoped_to_the_owner(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        other = await UserRepository(session).create(
            email=f"{uuid.uuid4().hex[:12]}@queryly.test",
            username=f"other_{uuid.uuid4().hex[:10]}",
            hashed_password="digest",
        )
        mine = await repository.create(user_id=user.id, title="Mine")
        await repository.create(user_id=other.id, title="Theirs")

        page = await repository.list_for_user(user.id, page_params())

        assert [item.id for item in page.items] == [mine.id]
        assert page.pagination.total_items == 1

    async def test_get_for_user_refuses_another_owner(
        self, session: AsyncSession, user: User
    ) -> None:
        repository = ConversationRepository(session)
        conversation = await repository.create(user_id=user.id, title="Mine")

        assert await repository.get_for_user(conversation.id, uuid.uuid4()) is None

    async def test_pagination_reports_totals(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        for index in range(5):
            await repository.create(user_id=user.id, title=f"Thread {index}")

        page = await repository.list_for_user(user.id, page_params(page=2, page_size=2))

        assert len(page.items) == 2
        assert page.pagination.total_items == 5
        assert page.pagination.total_pages == 3
        assert page.pagination.has_next is True
        assert page.pagination.has_previous is True

    async def test_sorting_by_title(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        for title in ("Beta", "Alpha", "Gamma"):
            await repository.create(user_id=user.id, title=title)

        page = await repository.list_for_user(
            user.id, page_params(sort_by="title", sort_order=SortOrder.ASC)
        )

        assert [item.title for item in page.items] == ["Alpha", "Beta", "Gamma"]

    async def test_search_by_title(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        await repository.create(user_id=user.id, title="Nearby plumbers")
        await repository.create(user_id=user.id, title="Hotels in Lahore")

        page = await repository.search_for_user(user.id, "plumb", page_params())

        assert [item.title for item in page.items] == ["Nearby plumbers"]

    async def test_message_counts(self, session: AsyncSession, user: User) -> None:
        conversations = ConversationRepository(session)
        messages = MessageRepository(session)
        first = await conversations.create(user_id=user.id, title="First")
        second = await conversations.create(user_id=user.id, title="Second")
        await messages.add_to_conversation(first.id, role=MessageRole.USER, content="hi")

        counts = await conversations.message_counts([first.id, second.id])

        assert counts == {first.id: 1, second.id: 0}

    async def test_deleting_a_user_cascades_to_conversations(
        self, session: AsyncSession, user: User
    ) -> None:
        conversations = ConversationRepository(session)
        await conversations.create(user_id=user.id, title="Doomed")

        await UserRepository(session).delete_by_id(user.id)

        assert await conversations.count_for_user(user.id) == 0


class TestMessageRepository:
    """Transcript ordering, aggregation and cascade behaviour."""

    @pytest_asyncio.fixture
    async def conversation_id(self, session: AsyncSession, user: User) -> uuid.UUID:
        """Create a conversation for the message tests."""
        conversation = await ConversationRepository(session).create(
            user_id=user.id, title="Transcript"
        )
        return conversation.id

    async def test_messages_read_chronologically(
        self, session: AsyncSession, conversation_id: uuid.UUID
    ) -> None:
        repository = MessageRepository(session)
        await repository.bulk_add(
            conversation_id,
            [
                {"role": MessageRole.SYSTEM, "content": "You are Queryly."},
                {"role": MessageRole.USER, "content": "Find plumbers."},
                {"role": MessageRole.ASSISTANT, "content": "Here you go.", "token_count": 12},
            ],
        )

        transcript = await repository.list_for_conversation(conversation_id)

        assert [message.role for message in transcript] == [
            MessageRole.SYSTEM,
            MessageRole.USER,
            MessageRole.ASSISTANT,
        ]

    async def test_latest_returns_the_tail_in_order(
        self, session: AsyncSession, conversation_id: uuid.UUID
    ) -> None:
        repository = MessageRepository(session)
        for index in range(5):
            await repository.add_to_conversation(
                conversation_id, role=MessageRole.USER, content=f"message {index}"
            )

        tail = await repository.latest(conversation_id, limit=2)

        assert [message.content for message in tail] == ["message 3", "message 4"]

    async def test_token_and_role_aggregates(
        self, session: AsyncSession, conversation_id: uuid.UUID
    ) -> None:
        repository = MessageRepository(session)
        await repository.bulk_add(
            conversation_id,
            [
                {"role": MessageRole.USER, "content": "a", "token_count": 3},
                {"role": MessageRole.ASSISTANT, "content": "b", "token_count": 7},
                {"role": MessageRole.ASSISTANT, "content": "c", "token_count": 5},
            ],
        )

        assert await repository.total_tokens(conversation_id) == 15
        assert await repository.count_by_role(conversation_id) == {
            MessageRole.USER: 1,
            MessageRole.ASSISTANT: 2,
        }

    async def test_total_tokens_of_an_empty_conversation(
        self, session: AsyncSession, conversation_id: uuid.UUID
    ) -> None:
        assert await MessageRepository(session).total_tokens(conversation_id) == 0

    async def test_deleting_a_conversation_cascades_to_messages(
        self, session: AsyncSession, conversation_id: uuid.UUID
    ) -> None:
        messages = MessageRepository(session)
        await messages.add_to_conversation(conversation_id, role=MessageRole.USER, content="hi")

        await ConversationRepository(session).delete_by_id(conversation_id)

        assert await messages.count_for_conversation(conversation_id) == 0

    async def test_bulk_delete(self, session: AsyncSession, conversation_id: uuid.UUID) -> None:
        repository = MessageRepository(session)
        created = await repository.bulk_add(
            conversation_id,
            [{"role": MessageRole.USER, "content": f"m{index}"} for index in range(3)],
        )

        removed = await repository.bulk_delete([message.id for message in created[:2]])

        assert removed == 2
        assert await repository.count_for_conversation(conversation_id) == 1


class TestSearchHistoryRepository:
    """History recording, aggregation and geographic filtering."""

    async def test_record_and_recent(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)
        await repository.record(user.id, query="plumbers", search_type=SearchType.BUSINESS)
        await repository.record(user.id, query="hotels", search_type=SearchType.HOTEL)

        recent = await repository.recent(user.id, limit=5)

        assert {entry.query for entry in recent} == {"plumbers", "hotels"}

    async def test_coordinates_round_trip(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)

        entry = await repository.record(
            user.id, query="plumbers", latitude=KARACHI[0], longitude=KARACHI[1]
        )

        assert float(entry.latitude) == pytest.approx(KARACHI[0])
        assert entry.has_coordinates is True

    async def test_counts_and_top_queries(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)
        for _ in range(3):
            await repository.record(user.id, query="plumbers", search_type=SearchType.BUSINESS)
        await repository.record(user.id, query="hotels", search_type=SearchType.HOTEL)

        assert await repository.count_by_type(user.id) == {
            SearchType.BUSINESS: 3,
            SearchType.HOTEL: 1,
        }
        assert (await repository.distinct_queries(user.id, limit=1)) == ["plumbers"]

    async def test_nearby_filters_by_bounding_box(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)
        await repository.record(user.id, query="near", latitude=KARACHI[0], longitude=KARACHI[1])
        await repository.record(user.id, query="far", latitude=LAHORE[0], longitude=LAHORE[1])

        page = await repository.nearby(
            *KARACHI, radius_km=50, params=page_params(), user_id=user.id
        )

        assert [entry.query for entry in page.items] == ["near"]

    async def test_clear_for_user(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)
        await repository.record(user.id, query="plumbers")

        assert await repository.clear_for_user(user.id) == 1
        assert await repository.count(filters={"user_id": user.id}) == 0

    async def test_delete_older_than(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)
        await repository.record(user.id, query="plumbers")

        removed = await repository.delete_older_than(utc_now(), user_id=user.id)

        assert removed == 1


class TestFavoriteRepository:
    """Bookmark uniqueness, listing and JSON payload handling."""

    async def test_add_or_update_is_idempotent(self, session: AsyncSession, user: User) -> None:
        repository = FavoriteRepository(session)

        first = await repository.add_or_update(
            user.id,
            favorite_type=FavoriteType.BUSINESS,
            external_id="node/123",
            title="Ali Plumbing",
            item_metadata={"phone": "111"},
        )
        second = await repository.add_or_update(
            user.id,
            favorite_type=FavoriteType.BUSINESS,
            external_id="node/123",
            title="Ali Plumbing & Sons",
            item_metadata={"phone": "222"},
        )

        assert first.id == second.id
        assert second.title == "Ali Plumbing & Sons"
        assert second.item_metadata == {"phone": "222"}
        assert await repository.count(filters={"user_id": user.id}) == 1

    async def test_is_favorited(self, session: AsyncSession, user: User) -> None:
        repository = FavoriteRepository(session)
        await repository.add_or_update(
            user.id, favorite_type=FavoriteType.HOTEL, external_id="way/9", title="Hotel"
        )

        assert await repository.is_favorited(user.id, FavoriteType.HOTEL, "way/9") is True
        assert await repository.is_favorited(user.id, FavoriteType.HOTEL, "way/10") is False

    async def test_listing_filters_by_type(self, session: AsyncSession, user: User) -> None:
        repository = FavoriteRepository(session)
        await repository.add_or_update(
            user.id, favorite_type=FavoriteType.HOTEL, external_id="way/9", title="Hotel"
        )
        await repository.add_or_update(
            user.id, favorite_type=FavoriteType.BUSINESS, external_id="node/1", title="Shop"
        )

        page = await repository.list_for_user(
            user.id, page_params(), favorite_type=FavoriteType.HOTEL
        )

        assert [item.title for item in page.items] == ["Hotel"]
        assert await repository.count_by_type(user.id) == {
            FavoriteType.HOTEL: 1,
            FavoriteType.BUSINESS: 1,
        }

    async def test_list_external_ids(self, session: AsyncSession, user: User) -> None:
        repository = FavoriteRepository(session)
        await repository.add_or_update(
            user.id, favorite_type=FavoriteType.PLACE, external_id="node/5", title="Park"
        )

        assert await repository.list_external_ids(user.id, FavoriteType.PLACE) == ["node/5"]

    async def test_delete_by_external(self, session: AsyncSession, user: User) -> None:
        repository = FavoriteRepository(session)
        await repository.add_or_update(
            user.id, favorite_type=FavoriteType.PLACE, external_id="node/5", title="Park"
        )

        assert await repository.delete_by_external(user.id, FavoriteType.PLACE, "node/5") is True
        assert await repository.delete_by_external(user.id, FavoriteType.PLACE, "node/5") is False


class TestBusinessSearchCacheRepository:
    """Cache reads honour expiry; writes refresh in place."""

    async def test_store_and_read_back(self, session: AsyncSession) -> None:
        repository = BusinessSearchRepository(session)

        await repository.store_response(
            "plumbers",
            provider=CacheProvider.OVERPASS,
            response_json={"elements": [{"id": 1}, {"id": 2}]},
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )
        cached = await repository.get_cached(
            "  Plumbers ",
            provider=CacheProvider.OVERPASS,
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        assert cached is not None
        assert cached.result_count == 2
        assert cached.is_expired is False

    async def test_expired_entries_are_not_returned(self, session: AsyncSession) -> None:
        repository = BusinessSearchRepository(session)
        await repository.store_response(
            "plumbers",
            provider=CacheProvider.OVERPASS,
            response_json={"elements": []},
            expires_at=expires_in(-60),
        )

        assert await repository.get_cached("plumbers", provider=CacheProvider.OVERPASS) is None

    async def test_storing_twice_refreshes_the_same_row(self, session: AsyncSession) -> None:
        repository = BusinessSearchRepository(session)

        first = await repository.store_response(
            "plumbers", provider=CacheProvider.OVERPASS, response_json={"elements": []}
        )
        second = await repository.store_response(
            "plumbers", provider=CacheProvider.OVERPASS, response_json={"elements": [{"id": 1}]}
        )

        assert first.id == second.id
        assert second.result_count == 1

    async def test_purge_expired(self, session: AsyncSession) -> None:
        repository = BusinessSearchRepository(session)
        await repository.store_response(
            "stale", provider=CacheProvider.OVERPASS, response_json={}, expires_at=expires_in(-60)
        )
        await repository.store_response("fresh", provider=CacheProvider.OVERPASS, response_json={})

        removed = await repository.purge_expired()

        assert removed >= 1
        assert await repository.get_cached("fresh", provider=CacheProvider.OVERPASS) is not None

    async def test_invalidate_provider(self, session: AsyncSession) -> None:
        repository = BusinessSearchRepository(session)
        await repository.store_response(
            "plumbers", provider=CacheProvider.OVERPASS, response_json={}
        )

        assert await repository.invalidate_provider(CacheProvider.OVERPASS.value) >= 1


class TestLocationCacheRepository:
    """Forward and reverse geocoding entries are cached separately."""

    async def test_forward_lookup(self, session: AsyncSession) -> None:
        repository = LocationCacheRepository(session)

        await repository.store_location(
            "Karachi,   Pakistan",
            provider=CacheProvider.NOMINATIM,
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            display_name="Karachi, Sindh, Pakistan",
        )
        cached = await repository.get_by_address(
            "Karachi, Pakistan", provider=CacheProvider.NOMINATIM
        )

        assert cached is not None
        assert cached.address == "Karachi, Pakistan"
        assert float(cached.latitude) == pytest.approx(KARACHI[0])

    async def test_reverse_lookup_uses_its_own_key(self, session: AsyncSession) -> None:
        repository = LocationCacheRepository(session)

        await repository.store_location(
            "Karachi, Pakistan",
            provider=CacheProvider.NOMINATIM,
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            reverse=True,
        )

        assert (
            await repository.get_by_coordinates(*KARACHI, provider=CacheProvider.NOMINATIM)
            is not None
        )
        assert (
            await repository.get_by_address("Karachi, Pakistan", provider=CacheProvider.NOMINATIM)
            is None
        )

    async def test_nearby(self, session: AsyncSession) -> None:
        repository = LocationCacheRepository(session)
        await repository.store_location(
            "Karachi", provider=CacheProvider.NOMINATIM, latitude=KARACHI[0], longitude=KARACHI[1]
        )
        await repository.store_location(
            "Lahore", provider=CacheProvider.NOMINATIM, latitude=LAHORE[0], longitude=LAHORE[1]
        )

        page = await repository.nearby(*KARACHI, radius_km=50, params=page_params())

        assert [entry.address for entry in page.items] == ["Karachi"]

    async def test_extend_pushes_the_expiry_back(self, session: AsyncSession) -> None:
        repository = LocationCacheRepository(session)
        entry = await repository.store_location(
            "Karachi",
            provider=CacheProvider.NOMINATIM,
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            ttl_seconds=60,
        )
        original = entry.expires_at

        await repository.extend(entry, ttl_seconds=3600)

        assert entry.expires_at > original


class TestGenericRepositoryContract:
    """The base repository's own API, exercised through a concrete subclass.

    Every repository inherits these, so they are checked once here rather than
    re-tested per model. They are the contract the service layer is written
    against: a change that quietly drops one would break callers far away.
    """

    async def test_get_by_finds_a_row_by_any_column(
        self, session: AsyncSession, user: User
    ) -> None:
        repository = UserRepository(session)

        found = await repository.get_by(username=user.username)

        assert found is not None
        assert found.id == user.id

    async def test_get_by_returns_none_when_nothing_matches(self, session: AsyncSession) -> None:
        assert await UserRepository(session).get_by(username="nobody-at-all") is None

    async def test_get_many_returns_the_rows_asked_for(
        self, session: AsyncSession, user: User
    ) -> None:
        repository = UserRepository(session)
        other = await repository.create(
            email=f"{uuid.uuid4().hex[:12]}@queryly.test",
            username=f"user_{uuid.uuid4().hex[:12]}",
            hashed_password="not-a-real-digest",
        )

        rows = await repository.get_many([user.id, other.id, uuid.uuid4()])

        assert {row.id for row in rows} == {user.id, other.id}

    async def test_list_all_returns_every_match(self, session: AsyncSession, user: User) -> None:
        rows = await UserRepository(session).list_all(filters={"id": user.id})

        assert [row.id for row in rows] == [user.id]

    async def test_paginate_bounds_the_page(self, session: AsyncSession, user: User) -> None:
        page = await UserRepository(session).paginate(page_params(page_size=1))

        assert len(page.items) == 1
        assert page.pagination.total_items >= 1

    async def test_update_by_id_writes_and_returns_the_row(
        self, session: AsyncSession, user: User
    ) -> None:
        updated = await UserRepository(session).update_by_id(user.id, full_name="Ada Lovelace")

        assert updated is not None
        assert updated.full_name == "Ada Lovelace"

    async def test_update_by_id_returns_none_for_a_missing_row(self, session: AsyncSession) -> None:
        assert await UserRepository(session).update_by_id(uuid.uuid4(), full_name="x") is None

    async def test_update_where_writes_every_match(self, session: AsyncSession, user: User) -> None:
        repository = UserRepository(session)

        changed = await repository.update_where({"id": user.id}, full_name="Ada Lovelace")
        # A bulk UPDATE is one statement rather than a load-modify-save, so the
        # instance in the identity map still holds the old value; the row is
        # re-read through a fresh session query to see what was written.
        stored = (
            await session.execute(select(User.full_name).where(User.id == user.id))
        ).scalar_one()

        assert changed == 1
        assert stored == "Ada Lovelace"

    async def test_exists_and_count_agree(self, session: AsyncSession, user: User) -> None:
        repository = UserRepository(session)

        assert await repository.exists(id=user.id) is True
        assert await repository.count(filters={"id": user.id}) == 1

    async def test_bulk_create_and_bulk_delete(self, session: AsyncSession, user: User) -> None:
        repository = FavoriteRepository(session)
        rows = await repository.bulk_create(
            [
                {
                    "user_id": user.id,
                    "title": f"Item {index}",
                    "type": FavoriteType.BUSINESS,
                    "external_id": f"node/{index}",
                }
                for index in range(3)
            ]
        )

        removed = await repository.bulk_delete([row.id for row in rows])

        assert len(rows) == 3
        assert removed == 3

    async def test_delete_where_removes_matching_rows(
        self, session: AsyncSession, user: User
    ) -> None:
        repository = FavoriteRepository(session)
        await repository.create(
            user_id=user.id,
            title="Item",
            type=FavoriteType.HOTEL,
            external_id="hotel/1",
        )

        removed = await repository.delete_where(user_id=user.id, type=FavoriteType.HOTEL)

        assert removed == 1

    async def test_an_unlisted_sort_field_is_ignored(
        self, session: AsyncSession, user: User
    ) -> None:
        """An unlisted sort field falls back to the default order.

        Sorting picks structure rather than a value, so it is allow-listed —
        but a client typo is not worth failing a whole listing over.
        """
        page = await UserRepository(session).paginate(page_params(sort_by="hashed_password"))

        assert page.pagination.total_items >= 1

    async def test_an_unlisted_filter_field_is_refused(
        self, session: AsyncSession, user: User
    ) -> None:
        """An unlisted filter field is refused outright.

        Unlike sorting, silently ignoring a filter would return rows the caller
        believes were excluded — a wrong answer rather than an odd order.
        """
        with pytest.raises(BadRequestError, match="hashed_password"):
            await UserRepository(session).count(filters={"hashed_password": "x"})


class TestSearchHistoryFiltering:
    """The filtered history page the two history modules share."""

    async def test_types_can_be_restricted(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)
        await repository.record_web_search(
            user.id,
            query="fastapi",
            search_type=SearchType.WEB,
            provider="tavily",
            result_count=1,
            duration_ms=10,
            cached=False,
        )
        await repository.record_web_search(
            user.id,
            query="plumber",
            search_type=SearchType.MAP,
            provider="overpass",
            result_count=2,
            duration_ms=20,
            cached=False,
        )

        page = await repository.filtered_page(user.id, page_params(), search_types=[SearchType.MAP])

        assert [entry.query for entry in page.items] == ["plumber"]

    async def test_a_provider_can_be_selected(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)
        await repository.record_web_search(
            user.id,
            query="fastapi",
            search_type=SearchType.WEB,
            provider="tavily",
            result_count=1,
            duration_ms=10,
            cached=False,
        )

        page = await repository.filtered_page(user.id, page_params(), provider="tavily")
        none = await repository.filtered_page(user.id, page_params(), provider="nobody")

        assert len(page.items) == 1
        assert none.items == []

    async def test_a_period_can_be_bounded(self, session: AsyncSession, user: User) -> None:
        repository = SearchHistoryRepository(session)
        await repository.record_web_search(
            user.id,
            query="fastapi",
            search_type=SearchType.WEB,
            provider="tavily",
            result_count=1,
            duration_ms=10,
            cached=False,
        )

        future = await repository.filtered_page(
            user.id, page_params(), since=utc_now() + timedelta(days=1)
        )
        past = await repository.filtered_page(
            user.id, page_params(), since=utc_now() - timedelta(days=1)
        )

        assert future.items == []
        assert len(past.items) == 1

    async def test_one_entry_can_be_deleted_by_its_owner(
        self, session: AsyncSession, user: User
    ) -> None:
        repository = SearchHistoryRepository(session)
        entry = await repository.record_web_search(
            user.id,
            query="fastapi",
            search_type=SearchType.WEB,
            provider="tavily",
            result_count=1,
            duration_ms=10,
            cached=False,
        )

        assert await repository.delete_for_user(entry.id, user.id) is True
        assert await repository.delete_for_user(entry.id, user.id) is False

    async def test_another_users_entry_is_untouchable(
        self, session: AsyncSession, user: User
    ) -> None:
        repository = SearchHistoryRepository(session)
        entry = await repository.record_web_search(
            user.id,
            query="fastapi",
            search_type=SearchType.WEB,
            provider="tavily",
            result_count=1,
            duration_ms=10,
            cached=False,
        )

        assert await repository.delete_for_user(entry.id, uuid.uuid4()) is False


class TestConversationState:
    """Archiving, pinning and the grouped state counts."""

    async def test_archiving_stamps_and_unpins(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        conversation = await repository.create(user_id=user.id, title="Thread")
        await repository.set_pinned(conversation, pinned=True)

        archived = await repository.set_archived(conversation, archived=True)

        assert archived.is_archived is True
        assert archived.archived_at is not None
        assert archived.is_pinned is False

    async def test_restoring_clears_the_stamp(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        conversation = await repository.create(user_id=user.id, title="Thread")
        await repository.set_archived(conversation, archived=True)

        restored = await repository.set_archived(conversation, archived=False)

        assert restored.is_archived is False
        assert restored.archived_at is None

    async def test_listing_filters_by_state(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        kept = await repository.create(user_id=user.id, title="Kept")
        hidden = await repository.create(user_id=user.id, title="Hidden")
        await repository.set_archived(hidden, archived=True)

        visible = await repository.list_by_activity(user.id, page_params(), archived=False)

        assert [item.id for item in visible.items] == [kept.id]

    async def test_pinned_threads_sort_first(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        await repository.create(user_id=user.id, title="Ordinary")
        pinned = await repository.create(user_id=user.id, title="Pinned")
        await repository.set_pinned(pinned, pinned=True)

        page = await repository.list_by_activity(user.id, page_params())

        assert page.items[0].id == pinned.id

    async def test_state_counts_come_back_together(self, session: AsyncSession, user: User) -> None:
        repository = ConversationRepository(session)
        await repository.create(user_id=user.id, title="Ordinary")
        archived = await repository.create(user_id=user.id, title="Archived")
        pinned = await repository.create(user_id=user.id, title="Pinned")
        await repository.set_archived(archived, archived=True)
        await repository.set_pinned(pinned, pinned=True)

        counts = await repository.count_by_state(user.id)

        assert counts == {"total": 3, "archived": 1, "pinned": 1}
