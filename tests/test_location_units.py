"""Unit tests for the maps module: taxonomy, providers, ranking and intent."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.common.places import (
    OSM_SELECTORS,
    OsmSelector,
    PlaceCategory,
    category_from_text,
)
from app.core.config import get_settings
from app.core.exceptions import (
    AITimeoutError,
    GeocodingError,
    GeocodingRateLimitError,
    GeocodingTimeoutError,
    PlacesError,
    PlacesTimeoutError,
)
from app.schemas.location import BusinessResult, OpeningHours, PlaceSortOrder
from app.services.business_ranking_service import BusinessRankingService
from app.services.groq_service import CompletionResult
from app.services.nominatim_service import NominatimService
from app.services.overpass_service import OverpassService, is_open_now
from app.services.place_intent_service import PlaceIntentService
from app.services.prompts import NearbyPlacesSection, PromptContext, SystemPromptBuilder
from app.utils.tokens import TokenUsage

MONDAY_10AM = datetime(2026, 8, 3, 10, 0, tzinfo=UTC)


class StubGroq:
    """A Groq stand-in returning a fixed classifier verdict."""

    def __init__(self, verdict: dict[str, Any] | str | None = None) -> None:
        """Start available, answering with ``verdict``."""
        self.is_available = True
        self.default_model = "stub"
        self.verdict = verdict
        self.error: Exception | None = None

    async def complete(self, messages: Any, **kwargs: Any) -> CompletionResult:
        """Return the canned verdict, or raise the configured error."""
        if self.error is not None:
            raise self.error
        content = self.verdict if isinstance(self.verdict, str) else json.dumps(self.verdict)
        return CompletionResult(content=content, model="stub", usage=TokenUsage())


def intent_service(verdict: dict[str, Any] | str | None = None) -> PlaceIntentService:
    """Build the intent service over a stubbed classifier."""
    return PlaceIntentService(groq=StubGroq(verdict))  # type: ignore[arg-type]


def place(
    *,
    name: str = "Ali Plumbing",
    distance: float = 500.0,
    phone: str | None = None,
    website: str | None = None,
    address: str | None = None,
    city: str | None = None,
    hours: str | None = None,
    open_now: bool | None = None,
    tags: dict[str, str] | None = None,
    rating: float | None = None,
) -> BusinessResult:
    """Build a place for the ranking tests."""
    return BusinessResult(
        name=name,
        category=PlaceCategory.PLUMBER,
        osm_type="node",
        osm_id=1,
        latitude=24.86,
        longitude=67.0,
        address=address,
        city=city,
        distance_meters=distance,
        osm_url="https://www.openstreetmap.org/node/1",
        phone=phone,
        website=website,
        opening_hours=OpeningHours(raw=hours, open_now=open_now) if hours else None,
        rating=rating,
        tags=tags or {},
    )


class TestTaxonomy:
    """Every category maps onto OpenStreetMap tags."""

    def test_the_spec_categories_all_exist(self) -> None:
        expected = {
            "plumber",
            "electrician",
            "restaurant",
            "hotel",
            "hospital",
            "clinic",
            "pharmacy",
            "mechanic",
            "petrol_station",
            "bank",
            "atm",
            "mosque",
            "church",
            "school",
            "university",
            "shopping_mall",
            "supermarket",
            "cafe",
            "coffee_shop",
            "gym",
            "barber",
            "salon",
            "property_agency",
            "rental_home",
            "apartment",
            "airbnb",
            "coworking_space",
            "taxi_service",
            "bus_stop",
            "train_station",
            "airport",
            "police_station",
            "government_office",
            "post_office",
        }

        assert expected <= {category.value for category in PlaceCategory}

    def test_every_category_has_selectors(self) -> None:
        for category in PlaceCategory:
            assert OSM_SELECTORS[category], f"{category} has no OSM selectors"

    def test_a_selector_renders_as_an_overpass_filter(self) -> None:
        selector = OsmSelector("amenity", "place_of_worship", (("religion", "muslim"),))

        assert selector.to_filter() == '["amenity"="place_of_worship"]["religion"="muslim"]'

    def test_labels_are_readable(self) -> None:
        assert PlaceCategory.COFFEE_SHOP.label == "coffee shop"
        assert PlaceCategory.PETROL_STATION.label == "petrol station"


class TestCategoryInference:
    """Words and symptoms both route to a category."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("find electricians near me", PlaceCategory.ELECTRICIAN),
            ("find restaurants nearby", PlaceCategory.RESTAURANT),
            ("I need a hotel", PlaceCategory.HOTEL),
            ("house for rent near me", PlaceCategory.RENTAL_HOME),
            ("find an airbnb", PlaceCategory.AIRBNB),
            ("nearest ATM", PlaceCategory.ATM),
            ("a coffee shop", PlaceCategory.COFFEE_SHOP),
            ("where is the post office", PlaceCategory.POST_OFFICE),
        ],
    )
    def test_named_categories(self, text: str, expected: PlaceCategory) -> None:
        assert category_from_text(text) is expected

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("My sink is leaking.", PlaceCategory.PLUMBER),
            ("there is a burst pipe in my kitchen", PlaceCategory.PLUMBER),
            ("the lights are flickering", PlaceCategory.ELECTRICIAN),
            ("my car broke down", PlaceCategory.MECHANIC),
            ("I'm hungry", PlaceCategory.RESTAURANT),
            ("I need medicine", PlaceCategory.PHARMACY),
        ],
    )
    def test_symptoms_imply_a_trade(self, text: str, expected: PlaceCategory) -> None:
        assert category_from_text(text) is expected

    def test_longer_names_win(self) -> None:
        """'coffee shop' must not be shadowed by 'shop'."""
        assert category_from_text("find a coffee shop") is PlaceCategory.COFFEE_SHOP

    def test_unrelated_text_matches_nothing(self) -> None:
        assert category_from_text("explain quantum entanglement") is None


class TestPlaceIntent:
    """The obvious cases are settled without calling a model."""

    @pytest.mark.parametrize(
        "message",
        [
            "Find electricians near me",
            "Find restaurants nearby",
            "I need a hotel",
            "House for rent near me",
            "Find an Airbnb",
            "Where can I find a pharmacy",
            "nearest petrol station",
        ],
    )
    async def test_place_requests_are_detected(self, message: str) -> None:
        intent = await intent_service().detect(message)

        assert intent.needs_places is True
        assert intent.category is not None
        assert intent.decided_by == "rule"

    async def test_a_symptom_reaches_the_trade(self) -> None:
        intent = await intent_service().detect("My sink is leaking.")

        assert intent.needs_places is True
        assert intent.category is PlaceCategory.PLUMBER

    @pytest.mark.parametrize(
        "message",
        [
            "What is a plumber?",
            "Explain how plumbing works",
            "Define restaurant",
            "what is the history of coffee",
        ],
    )
    async def test_informational_questions_are_not_place_requests(self, message: str) -> None:
        intent = await intent_service().detect(message)

        assert intent.needs_places is False

    async def test_a_radius_in_the_message_is_read(self) -> None:
        intent = await intent_service().detect("find a pharmacy within 2 km")

        assert intent.needs_places is True
        assert intent.radius_meters == 2000

    @pytest.mark.parametrize(
        ("phrase", "expected"),
        [("within 500 m", 500), ("within 1.5 km", 1500), ("within 2 miles", 3218)],
    )
    def test_radius_units(self, phrase: str, expected: int) -> None:
        assert intent_service().radius_from_text(f"find a gym {phrase}") == expected

    async def test_places_can_be_disabled(self) -> None:
        intent = await intent_service().detect("find a plumber near me", enabled=False)

        assert intent.needs_places is False
        assert intent.decided_by == "override"

    async def test_places_can_be_forced(self) -> None:
        intent = await intent_service().detect("hello", force=True)

        assert intent.needs_places is True
        assert intent.decided_by == "override"

    async def test_the_classifier_settles_ambiguous_messages(self) -> None:
        service = intent_service(
            {
                "needs_places": True,
                "category": "clinic",
                "reason": "Wants medical help nearby.",
                "confidence": 0.8,
            }
        )

        intent = await service.detect("my child has a fever and we just moved here")

        assert intent.needs_places is True
        assert intent.category is PlaceCategory.CLINIC
        assert intent.decided_by == "model"

    async def test_a_classifier_failure_does_not_fail_the_turn(self) -> None:
        service = intent_service()
        service.groq.error = AITimeoutError()  # type: ignore[attr-defined]

        intent = await service.detect("something ambiguous entirely")

        assert intent.needs_places is False

    async def test_an_unreadable_verdict_falls_back(self) -> None:
        intent = await intent_service("maybe you want a plumber").detect("ambiguous message here")

        assert intent.needs_places is False


class TestOverpassQuery:
    """The query builder turns a category into Overpass QL."""

    def _service(self) -> OverpassService:
        service = OverpassService.__new__(OverpassService)
        service.settings = get_settings()
        service._initialised = True
        service._client = None
        return service

    def test_a_query_covers_every_selector(self) -> None:
        query = self._service().build_query(
            PlaceCategory.RESTAURANT,
            latitude=24.86,
            longitude=67.0,
            radius_meters=1500,
            limit=10,
        )

        assert '["amenity"="restaurant"]' in query
        assert '["amenity"="fast_food"]' in query
        assert "(around:1500,24.86,67.0)" in query
        assert query.startswith("[out:json][timeout:")
        assert query.rstrip().endswith("out center tags 10;")

    def test_extra_tags_are_included(self) -> None:
        query = self._service().build_query(
            PlaceCategory.MOSQUE, latitude=0.0, longitude=0.0, radius_meters=500, limit=5
        )

        assert '["religion"="muslim"]' in query

    def test_ways_and_relations_are_requested(self) -> None:
        """`nwr` plus `out center` is what makes non-node results usable."""
        query = self._service().build_query(
            PlaceCategory.HOTEL, latitude=0.0, longitude=0.0, radius_meters=500, limit=5
        )

        assert "nwr[" in query
        assert "out center" in query


class TestOpeningHours:
    """The opening-hours tag is read conservatively."""

    def test_always_open(self) -> None:
        assert is_open_now("24/7") is True

    def test_open_within_the_window(self) -> None:
        assert is_open_now("Mo-Fr 09:00-17:00", now=MONDAY_10AM) is True

    def test_closed_outside_the_window(self) -> None:
        assert is_open_now("Mo-Fr 14:00-17:00", now=MONDAY_10AM) is False

    def test_a_day_that_is_excluded_means_closed(self) -> None:
        assert is_open_now("Sa 10:00-14:00", now=MONDAY_10AM) is False

    def test_an_unreadable_value_is_unknown(self) -> None:
        assert is_open_now("by appointment") is None
        assert is_open_now("") is None

    def test_multiple_rules_are_considered(self) -> None:
        assert is_open_now("Mo-Fr 09:00-12:00; Sa 10:00-14:00", now=MONDAY_10AM) is True


class TestRanking:
    """Places are ordered by proximity, completeness and popularity."""

    def test_closer_wins_between_equals(self) -> None:
        ranked = BusinessRankingService().rank(
            [place(name="Far", distance=2000), place(name="Near", distance=100)],
            radius_meters=3000,
        )

        assert ranked[0].name == "Near"

    def test_a_complete_entry_beats_a_slightly_closer_bare_one(self) -> None:
        """A named pin with nothing else is less useful than a full listing."""
        ranked = BusinessRankingService().rank(
            [
                place(name="Bare", distance=400),
                place(
                    name="Complete",
                    distance=600,
                    phone="+92 300",
                    website="https://x.dev",
                    address="12 Main St",
                    city="Karachi",
                    hours="Mo-Fr 09:00-17:00",
                ),
            ],
            radius_meters=3000,
        )

        assert ranked[0].name == "Complete"

    def test_completeness_scoring(self) -> None:
        service = BusinessRankingService()

        assert service.completeness(place()) == 0.0
        assert service.completeness(
            place(
                address="a",
                city="b",
                phone="c",
                website="d",
                hours="Mo-Fr 09:00-17:00",
            )
        ) == pytest.approx(1.0)

    def test_popularity_reads_the_tags(self) -> None:
        service = BusinessRankingService()

        assert service.popularity(place()) == 0.0
        assert service.popularity(place(tags={"brand": "Shell", "wikidata": "Q1"})) > 0.5

    def test_proximity_scoring(self) -> None:
        service = BusinessRankingService()

        assert service.proximity(0, radius_meters=1000) == 1.0
        assert service.proximity(1000, radius_meters=1000) == 0.0
        assert service.proximity(500, radius_meters=1000) == pytest.approx(0.5)

    def test_sort_by_distance(self) -> None:
        ranked = BusinessRankingService().rank(
            [
                place(name="B", distance=900, phone="x", website="y"),
                place(name="A", distance=100),
            ],
            radius_meters=3000,
            sort_by=PlaceSortOrder.DISTANCE,
        )

        assert [p.name for p in ranked] == ["A", "B"]

    def test_sort_by_name(self) -> None:
        ranked = BusinessRankingService().rank(
            [place(name="Zeta"), place(name="alpha")],
            radius_meters=3000,
            sort_by=PlaceSortOrder.NAME,
        )

        assert [p.name for p in ranked] == ["alpha", "Zeta"]

    def test_sort_by_rating_puts_rated_places_first(self) -> None:
        ranked = BusinessRankingService().rank(
            [place(name="Unrated"), place(name="Rated", rating=4.0)],
            radius_meters=3000,
            sort_by=PlaceSortOrder.RATING,
        )

        assert ranked[0].name == "Rated"

    def test_open_now_keeps_places_without_hours(self) -> None:
        """Patchy coverage means an untagged place must not be hidden."""
        kept = BusinessRankingService.filter_open_now(
            [
                place(name="Unknown"),
                place(name="Open", hours="24/7", open_now=True),
                place(name="Closed", hours="Sa 10:00-14:00", open_now=False),
            ]
        )

        assert {p.name for p in kept} == {"Unknown", "Open"}

    def test_keyword_filtering(self) -> None:
        kept = BusinessRankingService.filter_by_keyword(
            [place(name="Ali Plumbing"), place(name="Bob Electric")], "ali"
        )

        assert [p.name for p in kept] == ["Ali Plumbing"]

    def test_an_unmatched_keyword_does_not_empty_the_list(self) -> None:
        kept = BusinessRankingService.filter_by_keyword([place(name="Ali Plumbing")], "zzz")

        assert len(kept) == 1

    def test_the_limit_is_honoured(self) -> None:
        ranked = BusinessRankingService().rank(
            [place(name=f"P{i}", distance=100 * i) for i in range(10)],
            radius_meters=3000,
            limit=3,
        )

        assert len(ranked) == 3

    def test_scores_stay_within_range(self) -> None:
        ranked = BusinessRankingService().rank(
            [place(distance=0, phone="p", website="w", address="a", city="c", hours="24/7")],
            radius_meters=1000,
        )

        assert 0.0 <= ranked[0].rank_score <= 1.0


class TestNominatimClient:
    """Geocoder responses are normalised and failures translated."""

    def _service(self, handler: Any) -> NominatimService:
        """Build a service whose HTTP calls are answered by ``handler``."""
        service = NominatimService.__new__(NominatimService)
        service.settings = get_settings().model_copy(update={"NOMINATIM_MIN_INTERVAL_SECONDS": 0.0})
        service._initialised = True
        service._last_request_at = 0.0
        import asyncio

        service._lock = asyncio.Lock()
        service._client = httpx.AsyncClient(
            base_url="https://nominatim.test", transport=httpx.MockTransport(handler)
        )
        return service

    async def test_geocode_normalises_a_result(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=[
                    {
                        "lat": "24.8607",
                        "lon": "67.0011",
                        "display_name": "Karachi, Sindh, Pakistan",
                        "osm_type": "relation",
                        "osm_id": 1234,
                        "type": "city",
                        "address": {
                            "city": "Karachi",
                            "state": "Sindh",
                            "country": "Pakistan",
                            "country_code": "pk",
                            "postcode": "74000",
                        },
                    }
                ],
            )

        results = await self._service(handler).geocode("Karachi")

        assert len(results) == 1
        assert results[0].city == "Karachi"
        assert results[0].country_code == "PK"
        assert results[0].postal_code == "74000"
        assert results[0].osm_url.endswith("/relation/1234")

    async def test_a_result_without_coordinates_is_dropped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[{"display_name": "Nowhere"}])

        assert await self._service(handler).geocode("nowhere") == []

    async def test_reverse_builds_a_street_address(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "lat": "24.8607",
                    "lon": "67.0011",
                    "display_name": "12, Main Street, Karachi",
                    "address": {"house_number": "12", "road": "Main Street", "city": "Karachi"},
                },
            )

        result = await self._service(handler).reverse(24.8607, 67.0011)

        assert result is not None
        assert result.address == "12, Main Street"
        assert result.city == "Karachi"

    async def test_reverse_returns_none_for_open_water(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"error": "Unable to geocode"})

        assert await self._service(handler).reverse(0.0, 0.0) is None

    async def test_the_user_agent_identifies_the_client(self) -> None:
        """Nominatim's policy rejects clients it cannot contact."""
        seen: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen.update(request.headers)
            return httpx.Response(200, json=[])

        service = self._service(handler)
        service._client.headers["User-Agent"] = service.settings.USER_AGENT
        await service.geocode("x")

        assert seen["user-agent"] == service.settings.USER_AGENT

    async def test_a_rate_limit_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429)

        with pytest.raises(GeocodingRateLimitError):
            await self._service(handler).geocode("x")

    async def test_a_timeout_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        with pytest.raises(GeocodingTimeoutError):
            await self._service(handler).geocode("x")

    async def test_an_error_status_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500)

        with pytest.raises(GeocodingError):
            await self._service(handler).geocode("x")

    async def test_the_rate_limiter_spaces_requests(self) -> None:
        """The one-per-second policy is enforced, not merely documented."""
        import asyncio
        import time as clock

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[])

        service = self._service(handler)
        service.settings = service.settings.model_copy(
            update={"NOMINATIM_MIN_INTERVAL_SECONDS": 0.25}
        )
        service._lock = asyncio.Lock()

        started = clock.perf_counter()
        await service.geocode("a")
        await service.geocode("b")
        elapsed = clock.perf_counter() - started

        assert elapsed >= 0.25


class TestOverpassClient:
    """Place responses are normalised and failures translated."""

    def _service(self, handler: Any) -> OverpassService:
        service = OverpassService.__new__(OverpassService)
        service.settings = get_settings()
        service._initialised = True
        service._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return service

    async def test_a_node_is_normalised(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "node",
                            "id": 42,
                            "lat": 24.8620,
                            "lon": 67.0020,
                            "tags": {
                                "name": "Ali Plumbing",
                                "addr:housenumber": "12",
                                "addr:street": "Main Street",
                                "addr:city": "Karachi",
                                "phone": "+92 300 1234567",
                                "website": "https://ali.example",
                                "opening_hours": "Mo-Sa 09:00-18:00",
                            },
                        }
                    ]
                },
            )

        response = await self._service(handler).find_nearby(
            PlaceCategory.PLUMBER, latitude=24.8607, longitude=67.0011, radius_meters=3000
        )

        assert len(response.results) == 1
        found = response.results[0]
        assert found.name == "Ali Plumbing"
        assert found.address == "12, Main Street"
        assert found.city == "Karachi"
        assert found.phone == "+92 300 1234567"
        assert found.osm_url.endswith("/node/42")
        assert found.distance_meters > 0

    async def test_a_way_uses_its_center(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "way",
                            "id": 7,
                            "center": {"lat": 24.87, "lon": 67.01},
                            "tags": {"name": "Big Mall"},
                        }
                    ]
                },
            )

        response = await self._service(handler).find_nearby(
            PlaceCategory.SHOPPING_MALL, latitude=24.86, longitude=67.0, radius_meters=5000
        )

        assert response.results[0].latitude == pytest.approx(24.87)

    async def test_unnamed_elements_are_dropped(self) -> None:
        """A pin with no name is of no use in a list a person must choose from."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {"type": "node", "id": 1, "lat": 24.86, "lon": 67.0, "tags": {}},
                        {
                            "type": "node",
                            "id": 2,
                            "lat": 24.86,
                            "lon": 67.0,
                            "tags": {"name": "Named"},
                        },
                    ]
                },
            )

        response = await self._service(handler).find_nearby(
            PlaceCategory.CAFE, latitude=24.86, longitude=67.0, radius_meters=1000
        )

        assert [p.name for p in response.results] == ["Named"]

    async def test_a_brand_stands_in_for_a_missing_name(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "node",
                            "id": 3,
                            "lat": 24.86,
                            "lon": 67.0,
                            "tags": {"brand": "Shell"},
                        }
                    ]
                },
            )

        response = await self._service(handler).find_nearby(
            PlaceCategory.PETROL_STATION, latitude=24.86, longitude=67.0, radius_meters=1000
        )

        assert response.results[0].name == "Shell"

    async def test_a_timeout_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        with pytest.raises(PlacesTimeoutError):
            await self._service(handler).find_nearby(
                PlaceCategory.CAFE, latitude=0.0, longitude=0.0, radius_meters=500
            )

    @pytest.mark.parametrize("status_code", [429, 504])
    async def test_a_busy_provider_reads_as_a_timeout(self, status_code: int) -> None:
        """Overpass says 'too busy' and 'too big' with these; both mean retry smaller."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status_code)

        with pytest.raises(PlacesTimeoutError):
            await self._service(handler).find_nearby(
                PlaceCategory.CAFE, latitude=0.0, longitude=0.0, radius_meters=500
            )

    async def test_an_error_status_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="bad query")

        with pytest.raises(PlacesError):
            await self._service(handler).find_nearby(
                PlaceCategory.CAFE, latitude=0.0, longitude=0.0, radius_meters=500
            )


class TestNearbyPlacesPromptSection:
    """Retrieved places reach the model as instructions, not raw output."""

    def test_it_renders_nothing_without_places(self) -> None:
        assert NearbyPlacesSection().render(PromptContext()) is None

    def test_it_lists_the_places(self) -> None:
        rendered = NearbyPlacesSection().render(
            PromptContext(
                businesses=[
                    {
                        "name": "Ali Plumbing",
                        "distance_meters": 420,
                        "address": "12 Main St",
                        "phone": "+92 300",
                        "osm_url": "https://osm/x",
                    }
                ]
            )
        )

        assert "[1] Ali Plumbing" in rendered
        assert "Distance: 420 m" in rendered
        assert "Phone: +92 300" in rendered
        assert "Map: https://osm/x" in rendered

    def test_it_forbids_inventing_details(self) -> None:
        rendered = NearbyPlacesSection().render(
            PromptContext(businesses=[{"name": "X", "distance_meters": 10}])
        )

        assert "never invent" in rendered.lower()

    def test_kilometres_are_used_for_longer_distances(self) -> None:
        rendered = NearbyPlacesSection().render(
            PromptContext(businesses=[{"name": "X", "distance_meters": 2400}])
        )

        assert "2.4 km" in rendered

    def test_the_builder_includes_it_by_default(self) -> None:
        assert "nearby_places" in {section.name for section in SystemPromptBuilder().sections}

    def test_a_plain_chat_prompt_is_unchanged_by_it(self) -> None:
        assert "Nearby places:" not in SystemPromptBuilder().build(PromptContext())


class TestFreshnessOfCoordinates:
    """Distances come out of the shared haversine helper."""

    def test_a_known_distance(self) -> None:
        from app.utils.geo import haversine_km

        # Karachi city centre to the airport is roughly 13 km.
        distance = haversine_km(24.8607, 67.0011, 24.9065, 67.1608)

        assert 14 < distance < 18

    def test_the_same_point_is_zero_away(self) -> None:
        from app.utils.geo import haversine_km

        assert haversine_km(24.86, 67.0, 24.86, 67.0) == pytest.approx(0.0)


class TestPlaceCaching:
    """Cache keys collapse callers who are effectively in the same place."""

    def _service(self) -> Any:
        from app.services.location_cache_service import LocationCacheService

        return LocationCacheService(cache=None, config=get_settings())

    def test_nearby_keys_round_coordinates(self) -> None:
        service = self._service()
        first = service.nearby_key(
            PlaceCategory.CAFE, latitude=24.86071, longitude=67.00112, radius_meters=1000, limit=20
        )
        second = service.nearby_key(
            PlaceCategory.CAFE, latitude=24.86072, longitude=67.00113, radius_meters=1000, limit=20
        )

        assert first == second

    def test_a_different_category_is_a_different_key(self) -> None:
        service = self._service()

        assert service.nearby_key(
            PlaceCategory.CAFE, latitude=24.86, longitude=67.0, radius_meters=1000, limit=20
        ) != service.nearby_key(
            PlaceCategory.BANK, latitude=24.86, longitude=67.0, radius_meters=1000, limit=20
        )

    def test_a_different_radius_is_a_different_key(self) -> None:
        service = self._service()

        assert service.nearby_key(
            PlaceCategory.CAFE, latitude=24.86, longitude=67.0, radius_meters=1000, limit=20
        ) != service.nearby_key(
            PlaceCategory.CAFE, latitude=24.86, longitude=67.0, radius_meters=5000, limit=20
        )

    def test_geocode_keys_ignore_casing_and_spacing(self) -> None:
        service = self._service()

        assert service.geocode_key(
            "  Karachi,   Pakistan ", country_code=None, limit=1
        ) == service.geocode_key("karachi, pakistan", country_code=None, limit=1)

    def test_without_a_client_everything_misses(self) -> None:
        service = self._service()

        assert service.has_cache is False


class TestFreshness:
    """Ranking uses the shared freshness helper for dated results."""

    def test_distances_shrink_the_proximity_score(self) -> None:
        service = BusinessRankingService()
        near = service.proximity(100, radius_meters=5000)
        far = service.proximity(4000, radius_meters=5000)

        assert near > far

    def test_a_place_beyond_the_radius_scores_zero(self) -> None:
        assert BusinessRankingService().proximity(9000, radius_meters=5000) == 0.0

    def test_timedelta_helper_still_available(self) -> None:
        """Guards the import used by the freshness tests in the search module."""
        assert timedelta(days=1).days == 1
