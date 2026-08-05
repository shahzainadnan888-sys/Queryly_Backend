"""Overpass place-search client.

The only place in the application that talks to Overpass. It turns a category
and a radius into an Overpass QL query, sends it, and normalises the elements
that come back into :class:`~app.schemas.location.BusinessResult`.

Overpass is a free, shared service running expensive queries, so every request
carries an explicit server-side timeout and a result cap, and searches are
cached aggressively one layer up.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Self

import httpx

from app.common.places import PlaceCategory
from app.core.config import Settings, settings
from app.core.constants import OVERPASS_PROVIDER, UpstreamName
from app.core.exceptions import (
    MapsUnavailableError,
    PlacesError,
    PlacesTimeoutError,
)
from app.core.http import build_client
from app.core.logging import get_logger
from app.schemas.location import BusinessResult, OpeningHours, osm_url_for, tags_to_dict
from app.services.metrics_service import track_upstream
from app.utils.datetime_utils import utc_now
from app.utils.geo import haversine_km

log = get_logger(__name__)

#: Elements Overpass may return; ``nwr`` asks for all three at once.
_ELEMENT_TYPES: Final[str] = "nwr"

#: Address tags Overpass elements carry, in the order they read best.
_ADDRESS_KEYS: Final[tuple[str, ...]] = ("addr:housenumber", "addr:street", "addr:suburb")
_CITY_KEYS: Final[tuple[str, ...]] = ("addr:city", "addr:town", "addr:village")
_PHONE_KEYS: Final[tuple[str, ...]] = ("phone", "contact:phone", "contact:mobile")
_WEBSITE_KEYS: Final[tuple[str, ...]] = ("website", "contact:website", "url")

#: Days as they appear in an ``opening_hours`` value.
_DAY_NAMES: Final[tuple[str, ...]] = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
_TIME_RANGE: Final[re.Pattern[str]] = re.compile(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})")


@dataclass(frozen=True, slots=True)
class PlacesProviderResponse:
    """A normalised answer from the place provider.

    Attributes:
        results: Normalised places, in provider order.
        provider: Name of the provider that answered.
        latency_ms: Wall-clock duration of the call.
        raw_count: How many elements the provider returned before filtering.
    """

    results: list[BusinessResult]
    provider: str = OVERPASS_PROVIDER
    latency_ms: float = 0.0
    raw_count: int = 0


class OverpassService:
    """Finds places around a point through the Overpass API."""

    _instance: Self | None = None

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        """Return the process-wide service instance."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, config: Settings | None = None) -> None:
        """Initialise the service without opening a connection."""
        if getattr(self, "_initialised", False):
            return
        self.settings: Settings = config or settings
        self._client: httpx.AsyncClient | None = None
        self._initialised = True

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @property
    def is_available(self) -> bool:
        """Whether the place provider is configured."""
        return self.settings.maps_enabled

    @property
    def provider(self) -> str:
        """Name of the provider this service talks to."""
        return OVERPASS_PROVIDER

    def connect(self) -> None:
        """Create the HTTP client. Idempotent."""
        if self._client is not None or not self.is_available:
            return
        self._client = build_client(
            timeout_seconds=self.settings.OVERPASS_TIMEOUT_SECONDS,
            headers={
                "User-Agent": self.settings.USER_AGENT,
                "Accept": "application/json",
            },
            config=self.settings,
        )
        log.info("Overpass client created (endpoint={})", self.settings.OVERPASS_API_URL)

    async def disconnect(self) -> None:
        """Close the HTTP client and release its connections."""
        if self._client is None:
            return
        await self._client.aclose()
        self._client = None
        log.info("Overpass client closed")

    @property
    def client(self) -> httpx.AsyncClient:
        """Return the live HTTP client.

        Raises:
            MapsUnavailableError: If the provider is not configured.
        """
        if self._client is None:
            self.connect()
        if self._client is None:
            raise MapsUnavailableError()
        return self._client

    # ------------------------------------------------------------------
    # Searching
    # ------------------------------------------------------------------
    def build_query(
        self,
        category: PlaceCategory,
        *,
        latitude: float,
        longitude: float,
        radius_meters: int,
        limit: int,
    ) -> str:
        """Build the Overpass QL for one nearby search.

        Every selector the category maps to becomes one clause of a union, and
        ``out center`` makes ways and relations report a representative point so
        a distance can be measured to any element type.

        Args:
            category: Kind of place to look for.
            latitude: Centre of the search.
            longitude: Centre of the search.
            radius_meters: How far to search.
            limit: Cap on returned elements.

        Returns:
            A complete Overpass QL program.
        """
        around = f"(around:{radius_meters},{latitude},{longitude})"
        clauses = "\n  ".join(
            f"{_ELEMENT_TYPES}{selector.to_filter()}{around};" for selector in category.selectors
        )
        return (
            f"[out:json][timeout:{self.settings.OVERPASS_QUERY_TIMEOUT_SECONDS}];\n"
            f"(\n  {clauses}\n);\n"
            f"out center tags {limit};"
        )

    async def find_nearby(
        self,
        category: PlaceCategory,
        *,
        latitude: float,
        longitude: float,
        radius_meters: int,
        limit: int = 20,
    ) -> PlacesProviderResponse:
        """Find places of a category around a point.

        Args:
            category: Kind of place to look for.
            latitude: Centre of the search.
            longitude: Centre of the search.
            radius_meters: How far to search.
            limit: Cap on returned elements.

        Returns:
            The normalised places, with the distance to each filled in.

        Raises:
            MapsUnavailableError: If the provider is not configured.
            PlacesTimeoutError: If it did not answer in time.
            PlacesError: If it rejected or failed the request.
        """
        query = self.build_query(
            category,
            latitude=latitude,
            longitude=longitude,
            radius_meters=radius_meters,
            limit=limit,
        )
        started = time.perf_counter()

        try:
            async with track_upstream(UpstreamName.OVERPASS):
                response = await self.client.post(
                    self.settings.OVERPASS_API_URL, content=query.encode("utf-8")
                )
                response.raise_for_status()
                body: dict[str, Any] = response.json()
        except httpx.TimeoutException as exc:
            log.warning("Overpass timed out after {:.0f}ms", self._elapsed(started))
            raise PlacesTimeoutError() from exc
        except httpx.HTTPStatusError as exc:
            self._raise_for_status(exc)
        except httpx.HTTPError as exc:
            log.error("Could not reach Overpass: {}", type(exc).__name__)
            raise PlacesError("The places service could not be reached.") from exc
        except ValueError as exc:
            log.error("Overpass returned a malformed body")
            raise PlacesError("The places service returned an unreadable response.") from exc

        elements = body.get("elements", []) if isinstance(body, dict) else []
        results = [
            normalised
            for element in elements
            if (
                normalised := self._to_result(
                    element, category=category, latitude=latitude, longitude=longitude
                )
            )
            is not None
        ]

        latency_ms = self._elapsed(started)
        log.info(
            "Overpass search ok (category={}, radius={}m, raw={}, kept={}, latency={:.0f}ms)",
            category.value,
            radius_meters,
            len(elements),
            len(results),
            latency_ms,
        )
        return PlacesProviderResponse(
            results=results,
            provider=OVERPASS_PROVIDER,
            latency_ms=latency_ms,
            raw_count=len(elements),
        )

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def health(self) -> dict[str, Any]:
        """Return a health report for the place provider."""
        report: dict[str, Any] = {"configured": self.is_available, "provider": OVERPASS_PROVIDER}
        if not self.is_available:
            report["healthy"] = False
            return report

        started = time.perf_counter()
        try:
            await self.find_nearby(
                PlaceCategory.PHARMACY,
                latitude=51.5074,
                longitude=-0.1278,
                radius_meters=500,
                limit=1,
            )
            report["healthy"] = True
        except Exception as exc:
            log.warning("Overpass health probe failed: {}", type(exc).__name__)
            report["healthy"] = False
            report["error"] = type(exc).__name__
        report["latency_ms"] = self._elapsed(started)
        return report

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _to_result(
        self,
        element: dict[str, Any],
        *,
        category: PlaceCategory,
        latitude: float,
        longitude: float,
    ) -> BusinessResult | None:
        """Normalise one Overpass element, or drop it when unusable.

        An element without a name is dropped: an unnamed node is of no use in a
        list a person is meant to choose from.

        Args:
            element: A raw Overpass element.
            category: Category the search was for.
            latitude: Centre of the search.
            longitude: Centre of the search.

        Returns:
            The normalised place, or ``None``.
        """
        tags = tags_to_dict(element.get("tags"))
        name = (tags.get("name") or tags.get("brand") or tags.get("operator") or "").strip()
        if not name:
            return None

        point = _element_point(element)
        if point is None:
            return None
        place_lat, place_lon = point

        osm_type = str(element.get("type") or "node")
        osm_id = element.get("id")
        if not isinstance(osm_id, int):
            return None

        distance_m = haversine_km(latitude, longitude, place_lat, place_lon) * 1000
        hours = tags.get("opening_hours")

        return BusinessResult(
            name=name,
            category=category,
            osm_type=osm_type,
            osm_id=osm_id,
            latitude=place_lat,
            longitude=place_lon,
            address=_join_tags(tags, _ADDRESS_KEYS),
            city=_first_tag(tags, _CITY_KEYS),
            distance_meters=round(distance_m, 1),
            osm_url=osm_url_for(osm_type, osm_id),
            phone=_first_tag(tags, _PHONE_KEYS),
            website=_first_tag(tags, _WEBSITE_KEYS),
            opening_hours=(OpeningHours(raw=hours, open_now=is_open_now(hours)) if hours else None),
            rating=_to_rating(tags.get("stars")),
            tags=tags,
        )

    @staticmethod
    def _elapsed(started: float) -> float:
        """Return milliseconds elapsed since ``started``."""
        return round((time.perf_counter() - started) * 1000, 2)

    @staticmethod
    def _raise_for_status(exc: httpx.HTTPStatusError) -> Any:
        """Translate an HTTP error status into an application error.

        Overpass answers ``429`` when a client exceeds its share and ``504``
        when a query outruns its server-side budget; both mean "come back with
        a smaller query", so both surface as a timeout rather than an outage.

        Raises:
            PlacesTimeoutError: On 429 or 504.
            PlacesError: On any other error status.
        """
        status_code = exc.response.status_code
        if status_code in {httpx.codes.TOO_MANY_REQUESTS, httpx.codes.GATEWAY_TIMEOUT}:
            log.warning("Overpass refused the query ({}): too busy or too large", status_code)
            raise PlacesTimeoutError(
                "The places service is busy. Please try a smaller radius."
            ) from exc

        log.error("Overpass returned {}: {}", status_code, exc.response.text[:200])
        raise PlacesError() from exc


def _element_point(element: dict[str, Any]) -> tuple[float, float] | None:
    """Return an element's representative coordinate.

    Nodes carry their own position; ways and relations carry a ``center``
    because the query asked for one.

    Args:
        element: A raw Overpass element.

    Returns:
        A ``(latitude, longitude)`` pair, or ``None`` when neither is present.
    """
    if (lat := element.get("lat")) is not None and (lon := element.get("lon")) is not None:
        return float(lat), float(lon)

    center = element.get("center")
    if isinstance(center, dict) and center.get("lat") is not None:
        return float(center["lat"]), float(center["lon"])
    return None


def _join_tags(tags: dict[str, str], keys: tuple[str, ...]) -> str | None:
    """Join the present tags among ``keys`` into one readable string."""
    parts = [tags[key] for key in keys if tags.get(key)]
    return ", ".join(parts) or None


def _first_tag(tags: dict[str, str], keys: tuple[str, ...]) -> str | None:
    """Return the first present tag among ``keys``."""
    for key in keys:
        if value := tags.get(key):
            return value
    return None


def _to_rating(value: Any) -> float | None:
    """Parse a star rating into a 0-5 score, ignoring anything unusable."""
    try:
        rating = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return rating if 0.0 <= rating <= 5.0 else None


def is_open_now(value: str, *, now: datetime | None = None) -> bool | None:
    """Decide whether an ``opening_hours`` value says a place is open.

    The tag is a small language of its own; this reads the common shapes —
    ``24/7``, ``Mo-Fr 09:00-17:00``, ``Sa 10:00-14:00`` — and returns ``None``
    for anything it cannot parse confidently, so an unclear value never
    masquerades as a definite "closed".

    Args:
        value: The raw ``opening_hours`` tag.
        now: Reference time. Defaults to now (UTC).

    Returns:
        ``True`` when open, ``False`` when closed, ``None`` when unreadable.
    """
    text = value.strip()
    if not text:
        return None
    if text in {"24/7", "Mo-Su 00:00-24:00"}:
        return True

    reference = now or utc_now()
    today = _DAY_NAMES[reference.weekday()]
    minutes_now = reference.hour * 60 + reference.minute
    understood = False

    for rule in text.split(";"):
        rule = rule.strip()
        if not rule or "off" in rule.lower():
            continue

        times = _TIME_RANGE.search(rule)
        if not times:
            continue

        # A readable rule that excludes today still tells us it is closed today,
        # so understanding is recorded before the day filter is applied.
        understood = True
        days_part = rule[: times.start()].strip()
        if days_part and not _covers_day(days_part, today):
            continue

        start = int(times.group(1)) * 60 + int(times.group(2))
        end = int(times.group(3)) * 60 + int(times.group(4))
        # A range that wraps past midnight, e.g. 20:00-02:00.
        within = (
            start <= minutes_now < end
            if start <= end
            else (minutes_now >= start or minutes_now < end)
        )
        if within:
            return True

    return False if understood else None


def _covers_day(days_part: str, today: str) -> bool:
    """Return whether a day specification includes ``today``.

    Args:
        days_part: The day portion of a rule, e.g. ``Mo-Fr`` or ``Sa,Su``.
        today: Two-letter name of the current day.

    Returns:
        Whether the rule applies today.
    """
    index = _DAY_NAMES.index(today)
    for token in days_part.replace(" ", "").split(","):
        if "-" in token:
            start_name, _, end_name = token.partition("-")
            if start_name in _DAY_NAMES and end_name in _DAY_NAMES:
                start = _DAY_NAMES.index(start_name)
                end = _DAY_NAMES.index(end_name)
                spans = start <= index <= end if start <= end else (index >= start or index <= end)
                if spans:
                    return True
        elif token == today:
            return True
    return False


#: Process-wide Overpass service.
overpass_service: Final[OverpassService] = OverpassService()


def get_overpass_service() -> OverpassService:
    """Return the shared Overpass service."""
    return overpass_service


async def init_maps() -> None:
    """Open the map clients during application startup."""
    from app.services.nominatim_service import nominatim_service

    nominatim_service.connect()
    overpass_service.connect()


async def close_maps() -> None:
    """Close the map clients during application shutdown."""
    from app.services.nominatim_service import nominatim_service

    await nominatim_service.disconnect()
    await overpass_service.disconnect()


__all__ = [
    "OverpassService",
    "PlacesProviderResponse",
    "close_maps",
    "get_overpass_service",
    "init_maps",
    "is_open_now",
    "overpass_service",
]
