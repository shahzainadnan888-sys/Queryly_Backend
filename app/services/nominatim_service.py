"""Nominatim geocoding client.

The only place in the application that talks to the geocoder. It resolves an
address into coordinates, a coordinate into an address, and free text into a
list of candidate places, normalising all three into
:class:`~app.schemas.location.LocationResponse`.

Nominatim is a free, community-run service with a usage policy: at most one
request per second from an application, and a ``User-Agent`` that identifies
who to contact. Both are enforced here — the rate limiter is not optional
politeness, it is what keeps the deployment from being blocked.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Final, Self

import httpx

from app.core.config import Settings, settings
from app.core.constants import NOMINATIM_PROVIDER, UpstreamName
from app.core.exceptions import (
    GeocodingError,
    GeocodingRateLimitError,
    GeocodingTimeoutError,
    MapsUnavailableError,
)
from app.core.http import build_client
from app.core.logging import get_logger
from app.schemas.location import LocationResponse, osm_url_for, osm_url_for_point
from app.services.metrics_service import track_upstream

log = get_logger(__name__)

_SEARCH_PATH: Final[str] = "/search"
_REVERSE_PATH: Final[str] = "/reverse"

#: Address components Nominatim may use for the locality, in preference order.
_CITY_KEYS: Final[tuple[str, ...]] = (
    "city",
    "town",
    "village",
    "municipality",
    "suburb",
    "county",
)
#: Components that together make a street address.
_STREET_KEYS: Final[tuple[str, ...]] = ("house_number", "road", "neighbourhood")


class NominatimService:
    """Resolves addresses and coordinates through Nominatim.

    The client is a process-wide singleton so that the one-request-per-second
    limit is shared by every caller in the process rather than per request.
    """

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
        self._lock = asyncio.Lock()
        self._last_request_at: float = 0.0
        self._initialised = True

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @property
    def is_available(self) -> bool:
        """Whether the geocoder is configured."""
        return self.settings.maps_enabled

    @property
    def provider(self) -> str:
        """Name of the provider this service talks to."""
        return NOMINATIM_PROVIDER

    def connect(self) -> None:
        """Create the HTTP client. Idempotent."""
        if self._client is not None or not self.is_available:
            return
        self._client = build_client(
            base_url=self.settings.NOMINATIM_BASE_URL,
            timeout_seconds=self.settings.NOMINATIM_TIMEOUT_SECONDS,
            headers={
                # Nominatim rejects clients it cannot identify.
                "User-Agent": self.settings.USER_AGENT,
                "Accept": "application/json",
            },
            config=self.settings,
        )
        log.info("Nominatim client created (base_url={})", self.settings.NOMINATIM_BASE_URL)

    async def disconnect(self) -> None:
        """Close the HTTP client and release its connections."""
        if self._client is None:
            return
        await self._client.aclose()
        self._client = None
        log.info("Nominatim client closed")

    @property
    def client(self) -> httpx.AsyncClient:
        """Return the live HTTP client.

        Raises:
            MapsUnavailableError: If the geocoder is not configured.
        """
        if self._client is None:
            self.connect()
        if self._client is None:
            raise MapsUnavailableError()
        return self._client

    # ------------------------------------------------------------------
    # Geocoding
    # ------------------------------------------------------------------
    async def geocode(
        self, address: str, *, limit: int = 1, country_code: str | None = None
    ) -> list[LocationResponse]:
        """Resolve an address into coordinates.

        Args:
            address: Address or place name to resolve.
            limit: Maximum candidates to return.
            country_code: ISO 3166-1 alpha-2 code to bias towards.

        Returns:
            The candidates, best first; empty when nothing matched.

        Raises:
            MapsUnavailableError: If the geocoder is not configured.
            GeocodingTimeoutError: If it did not answer in time.
            GeocodingRateLimitError: If the usage policy limit was hit.
            GeocodingError: If it rejected or failed the request.
        """
        params: dict[str, Any] = {
            "q": address.strip(),
            "format": "jsonv2",
            "addressdetails": 1,
            "limit": max(1, limit),
        }
        if country_code:
            params["countrycodes"] = country_code.lower()

        payload = await self._request(_SEARCH_PATH, params)
        results = payload if isinstance(payload, list) else []
        return [parsed for item in results if (parsed := self._to_location(item)) is not None]

    async def reverse(self, latitude: float, longitude: float) -> LocationResponse | None:
        """Resolve a coordinate into an address.

        Args:
            latitude: Latitude in decimal degrees.
            longitude: Longitude in decimal degrees.

        Returns:
            The place at that point, or ``None`` when nothing is mapped there.

        Raises:
            MapsUnavailableError: If the geocoder is not configured.
            GeocodingTimeoutError: If it did not answer in time.
            GeocodingRateLimitError: If the usage policy limit was hit.
            GeocodingError: If it rejected or failed the request.
        """
        payload = await self._request(
            _REVERSE_PATH,
            {
                "lat": latitude,
                "lon": longitude,
                "format": "jsonv2",
                "addressdetails": 1,
                "zoom": 18,
            },
        )
        if not isinstance(payload, dict) or payload.get("error"):
            return None
        return self._to_location(payload)

    async def search_places(
        self,
        query: str,
        *,
        limit: int = 5,
        latitude: float | None = None,
        longitude: float | None = None,
        country_code: str | None = None,
    ) -> list[LocationResponse]:
        """Search for places matching free text.

        Args:
            query: What to look for.
            limit: Maximum results to return.
            latitude: Latitude to bias results towards.
            longitude: Longitude to bias results towards.
            country_code: ISO 3166-1 alpha-2 code to restrict to.

        Returns:
            The matching places, best first.

        Raises:
            MapsUnavailableError: If the geocoder is not configured.
            GeocodingTimeoutError: If it did not answer in time.
            GeocodingRateLimitError: If the usage policy limit was hit.
            GeocodingError: If it rejected or failed the request.
        """
        params: dict[str, Any] = {
            "q": query.strip(),
            "format": "jsonv2",
            "addressdetails": 1,
            "limit": max(1, limit),
        }
        if country_code:
            params["countrycodes"] = country_code.lower()
        if latitude is not None and longitude is not None:
            # A viewbox biases, rather than restricts, when bounded is off.
            delta = 0.5
            params["viewbox"] = (
                f"{longitude - delta},{latitude + delta},{longitude + delta},{latitude - delta}"
            )

        payload = await self._request(_SEARCH_PATH, params)
        results = payload if isinstance(payload, list) else []
        return [parsed for item in results if (parsed := self._to_location(item)) is not None]

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def health(self) -> dict[str, Any]:
        """Return a health report for the geocoder."""
        report: dict[str, Any] = {
            "configured": self.is_available,
            "provider": NOMINATIM_PROVIDER,
        }
        if not self.is_available:
            report["healthy"] = False
            return report

        started = time.perf_counter()
        try:
            await self.reverse(0.0, 0.0)
            report["healthy"] = True
        except Exception as exc:
            log.warning("Nominatim health probe failed: {}", type(exc).__name__)
            report["healthy"] = False
            report["error"] = type(exc).__name__
        report["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
        return report

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _request(self, path: str, params: dict[str, Any]) -> Any:
        """Perform one rate-limited request and return the decoded body.

        Args:
            path: Endpoint path.
            params: Query parameters.

        Returns:
            The decoded JSON body.

        Raises:
            GeocodingTimeoutError: On a timeout.
            GeocodingRateLimitError: On a 429.
            GeocodingError: On any other failure.
        """
        await self._throttle()
        started = time.perf_counter()

        try:
            async with track_upstream(UpstreamName.NOMINATIM):
                response = await self.client.get(path, params=params)
                response.raise_for_status()
                body = response.json()
        except httpx.TimeoutException as exc:
            log.warning("Nominatim timed out after {:.0f}ms", self._elapsed(started))
            raise GeocodingTimeoutError() from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if status_code == httpx.codes.TOO_MANY_REQUESTS:
                log.warning("Nominatim rate limited the client")
                raise GeocodingRateLimitError() from exc
            log.error("Nominatim returned {}", status_code)
            raise GeocodingError() from exc
        except httpx.HTTPError as exc:
            log.error("Could not reach Nominatim: {}", type(exc).__name__)
            raise GeocodingError("The geocoding service could not be reached.") from exc
        except ValueError as exc:
            log.error("Nominatim returned a malformed body")
            raise GeocodingError("The geocoding service returned an unreadable response.") from exc

        log.debug("Nominatim {} ok in {:.0f}ms", path, self._elapsed(started))
        return body

    async def _throttle(self) -> None:
        """Wait until the next request is allowed by the usage policy."""
        interval = self.settings.NOMINATIM_MIN_INTERVAL_SECONDS
        if interval <= 0:
            return

        async with self._lock:
            elapsed = time.monotonic() - self._last_request_at
            if elapsed < interval:
                await asyncio.sleep(interval - elapsed)
            self._last_request_at = time.monotonic()

    def _to_location(self, item: dict[str, Any]) -> LocationResponse | None:
        """Normalise one Nominatim result, or drop it when unusable.

        Args:
            item: A raw result.

        Returns:
            The normalised place, or ``None`` when it carries no coordinates.
        """
        latitude = _to_float(item.get("lat"))
        longitude = _to_float(item.get("lon"))
        if latitude is None or longitude is None:
            return None

        raw_address = item.get("address")
        address: dict[str, Any] = raw_address if isinstance(raw_address, dict) else {}
        osm_type = _osm_type_of(item)
        osm_id = item.get("osm_id")

        return LocationResponse(
            display_name=str(item.get("display_name") or "").strip() or f"{latitude}, {longitude}",
            latitude=latitude,
            longitude=longitude,
            address=_street_address(address),
            city=_first_of(address, _CITY_KEYS),
            state=address.get("state") or address.get("region"),
            country=address.get("country"),
            country_code=(address.get("country_code") or "").upper() or None,
            postal_code=address.get("postcode"),
            place_type=item.get("type") or item.get("category"),
            osm_url=(
                osm_url_for(osm_type, int(osm_id))
                if osm_type and isinstance(osm_id, int | str) and str(osm_id).isdigit()
                else osm_url_for_point(latitude, longitude)
            ),
            provider=NOMINATIM_PROVIDER,
        )

    @staticmethod
    def _elapsed(started: float) -> float:
        """Return milliseconds elapsed since ``started``."""
        return round((time.perf_counter() - started) * 1000, 2)


def _osm_type_of(item: dict[str, Any]) -> str | None:
    """Return the element type of a result, when it names one."""
    osm_type = str(item.get("osm_type") or "").lower()
    return osm_type if osm_type in {"node", "way", "relation"} else None


def _street_address(address: dict[str, Any]) -> str | None:
    """Build a street address from Nominatim's address components."""
    parts = [str(address[key]) for key in _STREET_KEYS if address.get(key)]
    return ", ".join(parts) or None


def _first_of(address: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    """Return the first present component among ``keys``."""
    for key in keys:
        if value := address.get(key):
            return str(value)
    return None


def _to_float(value: Any) -> float | None:
    """Parse a coordinate, returning ``None`` when it is unusable."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


#: Process-wide Nominatim service.
nominatim_service: Final[NominatimService] = NominatimService()


def get_nominatim_service() -> NominatimService:
    """Return the shared Nominatim service."""
    return nominatim_service


__all__ = ["NominatimService", "get_nominatim_service", "nominatim_service"]
