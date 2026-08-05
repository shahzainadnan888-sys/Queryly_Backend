"""End-to-end tests for the maps, geocoding and nearby-place endpoints.

Both OpenStreetMap services are stubbed: these assert the module's own
behaviour — resolution, caching, ranking, history, and the assistant's decision
to look for a place at all — without leaning on free community infrastructure
or on what happens to be mapped near a coordinate today.

Skipped unless ``QUERYLY_DB_TESTS=1`` is set, since PostgreSQL and Redis are
real:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_location_api.py
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.places import PlaceCategory
from app.core.config import Settings, get_settings
from app.core.database import (
    close_database,
    db_manager,
    get_db_session,
    get_session_factory,
    init_database,
)
from app.core.dependencies import get_ai_client, get_geocoder, get_place_provider
from app.core.exceptions import PlacesTimeoutError
from app.core.redis import close_redis, init_redis, redis_manager
from app.repositories.user_repository import UserRepository
from app.schemas.location import BusinessResult, LocationResponse, OpeningHours
from app.services.groq_service import ChatMessage, CompletionChunk, CompletionResult
from app.services.overpass_service import PlacesProviderResponse
from app.utils.tokens import TokenUsage
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the location integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
AUTH = "/api/v1/auth"
LOCATION = "/api/v1/location"
SEARCH = "/api/v1/search"
ANSWER = "I found several plumbers near you.\n\n- **Ali Plumbing** — 420 m away"
KARACHI = (24.8607, 67.0011)


class StubGroq:
    """A Groq stand-in that classifies, then answers."""

    def __init__(self) -> None:
        """Answer classifications negatively and turns with the canned answer."""
        self.is_available = True
        self.default_model = "llama-3.3-70b-versatile"
        self.answer = ANSWER
        self.place_verdict: dict[str, Any] = {
            "needs_places": False,
            "category": None,
            "reason": "Stub.",
        }
        self.search_verdict: dict[str, Any] = {
            "needs_search": False,
            "category": "web",
            "query": "x",
            "reason": "Stub.",
        }
        self.prompts: list[list[ChatMessage]] = []

    def _verdict_for(self, messages: Sequence[ChatMessage]) -> str | None:
        """Return the verdict this classification call expects, if it is one."""
        system = messages[0].get("content", "").lower() if messages else ""
        if "nearby place or business" in system:
            return json.dumps(self.place_verdict)
        if "requires a live web search" in system:
            return json.dumps(self.search_verdict)
        return None

    async def complete(self, messages: Sequence[ChatMessage], **kwargs: Any) -> CompletionResult:
        """Return a verdict for a classification, else the canned answer."""
        self.prompts.append(list(messages))
        content = self._verdict_for(messages) or self.answer
        return CompletionResult(
            content=content,
            model=kwargs.get("model") or self.default_model,
            usage=TokenUsage(prompt_tokens=40, completion_tokens=15, total_tokens=55),
            finish_reason="stop",
        )

    async def stream(
        self, messages: Sequence[ChatMessage], **kwargs: Any
    ) -> AsyncIterator[CompletionChunk]:
        """Stream the canned answer word by word."""
        self.prompts.append(list(messages))
        model = kwargs.get("model") or self.default_model
        words = self.answer.split(" ")
        for index, word in enumerate(words):
            suffix = "" if index == len(words) - 1 else " "
            yield CompletionChunk(delta=f"{word}{suffix}", model=model)
        yield CompletionChunk(
            done=True,
            model=model,
            usage=TokenUsage(prompt_tokens=40, completion_tokens=15, total_tokens=55),
            finish_reason="stop",
        )


class StubNominatim:
    """A geocoder stand-in returning fixed places."""

    def __init__(self) -> None:
        """Start available, resolving everything to Karachi."""
        self.is_available = True
        self.provider = "nominatim"
        self.geocode_calls: list[str] = []
        self.reverse_calls: list[tuple[float, float]] = []
        self.result = LocationResponse(
            display_name="Karachi, Sindh, Pakistan",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            city="Karachi",
            country="Pakistan",
            country_code="PK",
            postal_code="74000",
            place_type="city",
            osm_url="https://www.openstreetmap.org/relation/1",
        )
        self.empty = False

    async def geocode(self, address: str, **kwargs: Any) -> list[LocationResponse]:
        """Return the canned place, or nothing when configured empty."""
        self.geocode_calls.append(address)
        return [] if self.empty else [self.result]

    async def reverse(self, latitude: float, longitude: float) -> LocationResponse | None:
        """Return the canned place for any coordinate."""
        self.reverse_calls.append((latitude, longitude))
        return None if self.empty else self.result

    async def search_places(self, query: str, **kwargs: Any) -> list[LocationResponse]:
        """Return the canned place for any query."""
        self.geocode_calls.append(query)
        return [] if self.empty else [self.result]


class StubOverpass:
    """A place-provider stand-in returning fixed results."""

    def __init__(self) -> None:
        """Start available, returning two plumbers."""
        self.is_available = True
        self.provider = "overpass"
        self.calls: list[tuple[PlaceCategory, int]] = []
        self.error: Exception | None = None
        self.results = [
            BusinessResult(
                name="Ali Plumbing",
                category=PlaceCategory.PLUMBER,
                osm_type="node",
                osm_id=1,
                latitude=24.8620,
                longitude=67.0020,
                address="12, Main Street",
                city="Karachi",
                distance_meters=420.0,
                osm_url="https://www.openstreetmap.org/node/1",
                phone="+92 300 1234567",
                website="https://ali.example",
                opening_hours=OpeningHours(raw="Mo-Sa 09:00-18:00", open_now=True),
                tags={"name": "Ali Plumbing"},
            ),
            BusinessResult(
                name="City Pipes",
                category=PlaceCategory.PLUMBER,
                osm_type="node",
                osm_id=2,
                latitude=24.8700,
                longitude=67.0100,
                distance_meters=1400.0,
                osm_url="https://www.openstreetmap.org/node/2",
                tags={"name": "City Pipes"},
            ),
        ]

    async def find_nearby(self, category: PlaceCategory, **kwargs: Any) -> PlacesProviderResponse:
        """Return the canned places, or raise the configured error."""
        self.calls.append((category, kwargs.get("radius_meters", 0)))
        if self.error is not None:
            raise self.error
        return PlacesProviderResponse(
            results=[place.model_copy() for place in self.results],
            provider="overpass",
            latency_ms=11.0,
            raw_count=len(self.results),
        )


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


@pytest.fixture
def groq() -> StubGroq:
    """Return the stub AI provider."""
    return StubGroq()


@pytest.fixture
def nominatim() -> StubNominatim:
    """Return the stub geocoder."""
    return StubNominatim()


@pytest.fixture
def overpass() -> StubOverpass:
    """Return the stub place provider."""
    return StubOverpass()


@pytest_asyncio.fixture
async def client(
    session: AsyncSession,
    groq: StubGroq,
    nominatim: StubNominatim,
    overpass: StubOverpass,
) -> AsyncIterator[AsyncClient]:
    """Return a client sharing the rolled-back session and every stub."""
    from app.main import create_application

    @asynccontextmanager
    async def test_session_scope() -> AsyncIterator[AsyncSession]:
        """Yield the shared test session without closing it."""
        yield session

    application: FastAPI = create_application(get_settings())
    application.dependency_overrides[get_db_session] = lambda: session
    application.dependency_overrides[get_session_factory] = lambda: test_session_scope
    application.dependency_overrides[get_ai_client] = lambda: groq
    application.dependency_overrides[get_geocoder] = lambda: nominatim
    application.dependency_overrides[get_place_provider] = lambda: overpass

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    application.dependency_overrides.clear()


@pytest_asyncio.fixture(autouse=True)
async def clean_cache(infrastructure: None) -> AsyncIterator[None]:
    """Remove the keys a test wrote to Redis."""
    yield
    settings: Settings = get_settings()
    cache = redis_manager.client
    for namespace in (
        "auth:revoked",
        "auth:reset",
        "search:results",
        "search:lock",
        "geo:forward",
        "geo:reverse",
        "geo:nearby",
    ):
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


async def nearby(client: AsyncClient, token: str, **payload: Any) -> dict[str, Any]:
    """Run a nearby search and return the envelope data."""
    response = await client.post(f"{LOCATION}/nearby", headers=bearer(token), json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]


class TestGeocoding:
    """Addresses resolve to coordinates, and back."""

    async def test_an_address_is_resolved(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{LOCATION}/geocode",
            headers=bearer(account["access_token"]),
            json={"address": "Karachi"},
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data[0]["city"] == "Karachi"
        assert data[0]["country_code"] == "PK"
        assert data[0]["latitude"] == pytest.approx(KARACHI[0])

    async def test_an_unresolvable_address_is_not_found(
        self, client: AsyncClient, nominatim: StubNominatim
    ) -> None:
        account = await register(client)
        nominatim.empty = True

        response = await client.post(
            f"{LOCATION}/geocode",
            headers=bearer(account["access_token"]),
            json={"address": "zzzz nowhere zzzz"},
        )

        assert response.status_code == 404
        assert response.json()["meta"]["error"]["code"] == "location_not_found"

    async def test_a_repeat_lookup_hits_the_cache(
        self, client: AsyncClient, nominatim: StubNominatim
    ) -> None:
        account = await register(client)
        await client.post(
            f"{LOCATION}/geocode",
            headers=bearer(account["access_token"]),
            json={"address": "Karachi"},
        )

        response = await client.post(
            f"{LOCATION}/geocode",
            headers=bearer(account["access_token"]),
            json={"address": "  KARACHI  "},
        )

        assert response.json()["data"][0]["cached"] is True
        assert len(nominatim.geocode_calls) == 1

    async def test_coordinates_are_resolved_to_an_address(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{LOCATION}/reverse-geocode",
            headers=bearer(account["access_token"]),
            json={"latitude": KARACHI[0], "longitude": KARACHI[1]},
        )

        assert response.status_code == 200
        assert response.json()["data"]["city"] == "Karachi"

    async def test_reverse_geocoding_caches_nearby_coordinates_together(
        self, client: AsyncClient, nominatim: StubNominatim
    ) -> None:
        """Callers metres apart should not each cost a request."""
        account = await register(client)
        await client.post(
            f"{LOCATION}/reverse-geocode",
            headers=bearer(account["access_token"]),
            json={"latitude": 24.86071, "longitude": 67.00112},
        )

        response = await client.post(
            f"{LOCATION}/reverse-geocode",
            headers=bearer(account["access_token"]),
            json={"latitude": 24.86072, "longitude": 67.00113},
        )

        assert response.json()["data"]["cached"] is True
        assert len(nominatim.reverse_calls) == 1

    async def test_open_water_is_not_found(
        self, client: AsyncClient, nominatim: StubNominatim
    ) -> None:
        account = await register(client)
        nominatim.empty = True

        response = await client.post(
            f"{LOCATION}/reverse-geocode",
            headers=bearer(account["access_token"]),
            json={"latitude": 0.0, "longitude": 0.0},
        )

        assert response.status_code == 404

    @pytest.mark.parametrize(
        "payload",
        [
            {"latitude": 91.0, "longitude": 0.0},
            {"latitude": 0.0, "longitude": 181.0},
            {"latitude": "north", "longitude": 0.0},
        ],
    )
    async def test_invalid_coordinates_are_rejected(
        self, client: AsyncClient, payload: dict[str, Any]
    ) -> None:
        account = await register(client)

        response = await client.post(
            f"{LOCATION}/reverse-geocode", headers=bearer(account["access_token"]), json=payload
        )

        assert response.status_code == 422

    async def test_place_search_returns_candidates(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{LOCATION}/search",
            headers=bearer(account["access_token"]),
            json={"query": "Karachi airport", "latitude": KARACHI[0], "longitude": KARACHI[1]},
        )

        assert response.status_code == 200
        assert len(response.json()["data"]) == 1

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        assert (await client.post(f"{LOCATION}/geocode", json={"address": "x"})).status_code == 401


class TestNearbySearch:
    """Places are found, ranked and returned around a point."""

    async def test_a_search_returns_ranked_places(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        assert data["total"] == 2
        assert data["category"] == "plumber"
        assert data["results"][0]["name"] == "Ali Plumbing"
        assert data["results"][0]["rank_score"] >= data["results"][1]["rank_score"]

    async def test_every_result_field_is_present(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        found = data["results"][0]
        assert set(found) >= {
            "name",
            "category",
            "latitude",
            "longitude",
            "address",
            "city",
            "distance_meters",
            "osm_url",
            "phone",
            "website",
            "opening_hours",
        }
        assert found["osm_url"].startswith("https://www.openstreetmap.org/")

    async def test_a_keyword_infers_the_category(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)

        await nearby(
            client,
            account["access_token"],
            keyword="plumbing",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        assert overpass.calls[0][0] is PlaceCategory.PLUMBER

    async def test_an_address_is_geocoded_first(
        self, client: AsyncClient, nominatim: StubNominatim
    ) -> None:
        account = await register(client)

        data = await nearby(
            client, account["access_token"], category="restaurant", address="Karachi"
        )

        assert nominatim.geocode_calls == ["Karachi"]
        assert data["center"]["latitude"] == pytest.approx(KARACHI[0])

    async def test_the_stored_location_is_used_when_none_is_given(
        self, client: AsyncClient
    ) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        data = await nearby(client, account["access_token"], category="cafe")

        assert data["center"]["latitude"] == pytest.approx(KARACHI[0])

    async def test_without_any_location_the_request_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{LOCATION}/nearby",
            headers=bearer(account["access_token"]),
            json={"category": "plumber"},
        )

        assert response.status_code == 400
        assert response.json()["meta"]["error"]["code"] == "location_required"

    async def test_coordinates_are_remembered(self, client: AsyncClient) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        response = await client.get(f"{LOCATION}/me", headers=bearer(account["access_token"]))

        data = response.json()["data"]
        assert data["latitude"] == pytest.approx(KARACHI[0])
        assert data["updated_at"] is not None

    async def test_saving_can_be_declined(self, client: AsyncClient) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            save_location=False,
        )

        response = await client.get(f"{LOCATION}/me", headers=bearer(account["access_token"]))

        assert response.json()["data"]["latitude"] is None

    async def test_a_location_can_be_forgotten(self, client: AsyncClient) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        await client.delete(f"{LOCATION}/me", headers=bearer(account["access_token"]))
        response = await client.get(f"{LOCATION}/me", headers=bearer(account["access_token"]))

        assert response.json()["data"]["latitude"] is None

    async def test_sorting_by_distance(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            sort_by="distance",
        )

        distances = [place["distance_meters"] for place in data["results"]]
        assert distances == sorted(distances)

    async def test_sorting_by_name(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            sort_by="name",
        )

        names = [place["name"] for place in data["results"]]
        assert names == sorted(names, key=str.casefold)

    async def test_the_radius_is_passed_to_the_provider(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)

        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            radius_meters=7500,
        )

        assert overpass.calls[0][1] == 7500

    async def test_a_search_without_a_category_or_keyword_is_rejected(
        self, client: AsyncClient
    ) -> None:
        account = await register(client)

        response = await client.post(
            f"{LOCATION}/nearby",
            headers=bearer(account["access_token"]),
            json={"latitude": KARACHI[0], "longitude": KARACHI[1]},
        )

        assert response.status_code == 422

    async def test_a_provider_failure_surfaces(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)
        overpass.error = PlacesTimeoutError()

        response = await client.post(
            f"{LOCATION}/nearby",
            headers=bearer(account["access_token"]),
            json={"category": "plumber", "latitude": KARACHI[0], "longitude": KARACHI[1]},
        )

        assert response.status_code == 504
        assert response.json()["meta"]["error"]["code"] == "places_timeout"

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        response = await client.post(f"{LOCATION}/nearby", json={"category": "plumber"})

        assert response.status_code == 401


class TestNearbyCaching:
    """Identical searches are served from Redis."""

    async def test_a_repeat_search_hits_the_cache(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)
        first = await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        second = await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        assert first["cached"] is False
        assert second["cached"] is True
        assert len(overpass.calls) == 1

    async def test_nearby_coordinates_share_a_cache_entry(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=24.86071,
            longitude=67.00112,
        )

        data = await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=24.86072,
            longitude=67.00113,
        )

        assert data["cached"] is True
        assert len(overpass.calls) == 1

    async def test_a_different_category_misses(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        await nearby(
            client,
            account["access_token"],
            category="cafe",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        assert len(overpass.calls) == 2

    async def test_the_cache_is_shared_between_users(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        """What is on the map is public, so one lookup serves everyone."""
        first = await register(client)
        second = await register(client)
        await nearby(
            client,
            first["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        data = await nearby(
            client,
            second["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        assert data["cached"] is True
        assert len(overpass.calls) == 1


class TestLocationHistory:
    """Nearby searches are recorded, separately from web searches."""

    async def test_a_search_is_recorded(self, client: AsyncClient) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
            radius_meters=2500,
        )

        response = await client.get(f"{LOCATION}/history", headers=bearer(account["access_token"]))

        assert response.status_code == 200
        body = assert_envelope(response.json())
        assert body["meta"]["pagination"]["total_items"] == 1
        entry = body["data"][0]
        assert entry["provider"] == "overpass"
        assert entry["result_count"] == 2
        assert entry["radius_meters"] == 2500
        assert entry["latitude"] == pytest.approx(KARACHI[0])
        assert entry["search_type"] == "map"

    async def test_history_is_private(self, client: AsyncClient) -> None:
        owner = await register(client)
        await nearby(
            client,
            owner["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )
        other = await register(client)

        response = await client.get(f"{LOCATION}/history", headers=bearer(other["access_token"]))

        assert response.json()["meta"]["pagination"]["total_items"] == 0

    async def test_history_paginates(self, client: AsyncClient) -> None:
        account = await register(client)
        for category in ("plumber", "cafe", "bank"):
            await nearby(
                client,
                account["access_token"],
                category=category,
                latitude=KARACHI[0],
                longitude=KARACHI[1],
            )

        response = await client.get(
            f"{LOCATION}/history",
            headers=bearer(account["access_token"]),
            params={"page": 2, "page_size": 2},
        )

        body = response.json()
        assert len(body["data"]) == 1
        assert body["meta"]["pagination"]["total_pages"] == 2

    async def test_statistics_are_reported(self, client: AsyncClient) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        response = await client.get(
            f"{LOCATION}/history/statistics", headers=bearer(account["access_token"])
        )

        data = response.json()["data"]
        assert data["total"] == 1
        assert data["cached"] == 0

    async def test_history_can_be_cleared(self, client: AsyncClient) -> None:
        account = await register(client)
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        deleted = await client.delete(
            f"{LOCATION}/history", headers=bearer(account["access_token"])
        )
        remaining = await client.get(f"{LOCATION}/history", headers=bearer(account["access_token"]))

        assert deleted.json()["data"]["deleted"] == 1
        assert remaining.json()["meta"]["pagination"]["total_items"] == 0

    async def test_clearing_spares_the_web_search_history(
        self, client: AsyncClient, groq: StubGroq
    ) -> None:
        """The two lists are separate to the user, so one clear must not empty both."""
        account = await register(client)
        groq.search_verdict = {
            "needs_search": True,
            "category": "web",
            "query": "q",
            "reason": "r",
        }
        await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={"message": "Latest news about python", "places_enabled": False},
        )
        await nearby(
            client,
            account["access_token"],
            category="plumber",
            latitude=KARACHI[0],
            longitude=KARACHI[1],
        )

        await client.delete(f"{LOCATION}/history", headers=bearer(account["access_token"]))

        web = await client.get(f"{SEARCH}/history", headers=bearer(account["access_token"]))
        assert web.json()["meta"]["pagination"]["total_items"] == 1

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        assert (await client.get(f"{LOCATION}/history")).status_code == 401
        assert (await client.delete(f"{LOCATION}/history")).status_code == 401


class TestAssistantIntegration:
    """The assistant looks for places on its own when a message calls for it."""

    async def test_a_place_request_without_a_location_asks_for_one(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)

        response = await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={"message": "Find plumbers near me"},
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["location_required"] is True
        assert data["place_intent"]["category"] == "plumber"
        assert "share your location" in data["answer"].lower()
        assert overpass.calls == []

    async def test_a_symptom_is_understood_as_a_trade(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={"message": "My sink is leaking."},
        )

        data = response.json()["data"]
        assert data["place_intent"]["needs_places"] is True
        assert data["place_intent"]["category"] == "plumber"

    async def test_coordinates_let_the_search_run_immediately(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)

        response = await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={
                "message": "My sink is leaking.",
                "latitude": KARACHI[0],
                "longitude": KARACHI[1],
            },
        )

        data = response.json()["data"]
        assert data["location_required"] is False
        assert len(data["places"]) == 2
        assert data["answer"] == ANSWER
        assert overpass.calls[0][0] is PlaceCategory.PLUMBER

    async def test_a_remembered_location_avoids_asking_again(self, client: AsyncClient) -> None:
        account = await register(client)
        await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={
                "message": "Find plumbers near me",
                "latitude": KARACHI[0],
                "longitude": KARACHI[1],
            },
        )

        response = await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={"message": "Now find me a pharmacy nearby"},
        )

        data = response.json()["data"]
        assert data["location_required"] is False
        assert data["place_intent"]["category"] == "pharmacy"

    async def test_the_places_reach_the_prompt(self, client: AsyncClient, groq: StubGroq) -> None:
        account = await register(client)

        await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={
                "message": "Find plumbers near me",
                "latitude": KARACHI[0],
                "longitude": KARACHI[1],
            },
        )

        system_prompt = groq.prompts[-1][0]["content"]
        assert "Nearby places:" in system_prompt
        assert "Ali Plumbing" in system_prompt
        assert "+92 300 1234567" in system_prompt

    async def test_an_ordinary_message_is_unaffected(
        self, client: AsyncClient, groq: StubGroq, overpass: StubOverpass
    ) -> None:
        account = await register(client)

        response = await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={"message": "Explain recursion to me"},
        )

        data = response.json()["data"]
        assert data["place_intent"]["needs_places"] is False
        assert data["places"] == []
        assert overpass.calls == []
        assert "Nearby places:" not in groq.prompts[-1][0]["content"]

    async def test_places_can_be_disabled_per_request(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        account = await register(client)

        response = await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={
                "message": "Find plumbers near me",
                "latitude": KARACHI[0],
                "longitude": KARACHI[1],
                "places_enabled": False,
            },
        )

        assert response.json()["data"]["place_intent"]["needs_places"] is False
        assert overpass.calls == []

    async def test_a_place_turn_is_recorded_in_the_location_history(
        self, client: AsyncClient
    ) -> None:
        account = await register(client)
        await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={
                "message": "Find plumbers near me",
                "latitude": KARACHI[0],
                "longitude": KARACHI[1],
            },
        )

        response = await client.get(f"{LOCATION}/history", headers=bearer(account["access_token"]))

        assert response.json()["meta"]["pagination"]["total_items"] == 1

    async def test_a_provider_failure_still_answers(
        self, client: AsyncClient, overpass: StubOverpass
    ) -> None:
        """A failed lookup degrades the answer rather than failing the turn."""
        account = await register(client)
        overpass.error = PlacesTimeoutError()

        response = await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={
                "message": "Find plumbers near me",
                "latitude": KARACHI[0],
                "longitude": KARACHI[1],
            },
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["places"] == []
        assert data["answer"] == ANSWER

    async def test_the_exchange_is_persisted_like_a_chat_turn(self, client: AsyncClient) -> None:
        account = await register(client)
        data = (
            await client.post(
                SEARCH,
                headers=bearer(account["access_token"]),
                json={
                    "message": "Find plumbers near me",
                    "latitude": KARACHI[0],
                    "longitude": KARACHI[1],
                },
            )
        ).json()["data"]

        detail = await client.get(
            f"/api/v1/chat/conversations/{data['conversation_id']}",
            headers=bearer(account["access_token"]),
        )

        messages = detail.json()["data"]["messages"]
        assert [message["role"] for message in messages] == ["user", "assistant"]

    async def test_asking_for_a_location_persists_nothing(self, client: AsyncClient) -> None:
        """The turn has not happened yet, so no half-exchange is stored."""
        account = await register(client)
        await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={"message": "Find plumbers near me"},
        )

        conversations = await client.get(
            "/api/v1/chat/conversations", headers=bearer(account["access_token"])
        )

        assert conversations.json()["meta"]["pagination"]["total_items"] == 0


class TestStreamingIntegration:
    """The stream announces the places, or asks for a location, up front."""

    async def test_places_are_announced_before_the_answer(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{SEARCH}/stream",
            headers=bearer(account["access_token"]),
            json={
                "message": "Find plumbers near me",
                "latitude": KARACHI[0],
                "longitude": KARACHI[1],
            },
        )

        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ") and "[DONE]" not in line
        ]
        assert events[0]["event"] == "places"
        assert len(events[0]["results"]) == 2
        assert {event["event"] for event in events} >= {"places", "decision", "start", "done"}

    async def test_a_missing_location_ends_the_stream_with_a_request(
        self, client: AsyncClient
    ) -> None:
        account = await register(client)

        response = await client.post(
            f"{SEARCH}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "Find plumbers near me"},
        )

        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ") and "[DONE]" not in line
        ]
        assert events[0]["event"] == "location_required"
        assert events[0]["category"] == "plumber"
        assert response.text.rstrip().endswith("data: [DONE]")


class TestUserLocationState:
    """The stored location is per-user and readable."""

    async def test_a_new_account_has_no_location(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{LOCATION}/me", headers=bearer(account["access_token"]))

        data = response.json()["data"]
        assert data["latitude"] is None
        assert data["updated_at"] is None

    async def test_the_profile_city_is_reported(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        repository = UserRepository(session)
        user = await repository.get(uuid.UUID(account["user"]["id"]))
        await repository.update(user, city="Karachi", country="PK")

        response = await client.get(f"{LOCATION}/me", headers=bearer(account["access_token"]))

        assert response.json()["data"]["city"] == "Karachi"

    async def test_a_profile_city_lets_the_assistant_search(
        self, client: AsyncClient, session: AsyncSession, overpass: StubOverpass
    ) -> None:
        """Someone who filled in a city should not be asked where they are."""
        account = await register(client)
        repository = UserRepository(session)
        user = await repository.get(uuid.UUID(account["user"]["id"]))
        await repository.update(user, city="Karachi", country="PK")

        response = await client.post(
            SEARCH,
            headers=bearer(account["access_token"]),
            json={"message": "Find plumbers near me"},
        )

        assert response.json()["data"]["location_required"] is False
        assert len(overpass.calls) == 1
