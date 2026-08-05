"""Tavily web-search client.

The only place in the application that talks to the search provider. It owns a
pooled HTTP client, maps our topical taxonomy onto the provider's parameters,
normalises every result into :class:`SearchResult`, and translates provider
failures into the application's error vocabulary.

Tavily's REST surface is a single endpoint, so it is called over ``httpx``
rather than through another SDK: that keeps timeout, retry and error handling
identical to the rest of the platform's outbound calls.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Final, Self
from urllib.parse import urlsplit

import httpx

from app.common.enums import SearchType
from app.core.config import Settings, settings
from app.core.constants import UpstreamName
from app.core.exceptions import (
    SearchProviderError,
    SearchRateLimitError,
    SearchTimeoutError,
    SearchUnavailableError,
)
from app.core.http import build_client
from app.core.logging import get_logger
from app.schemas.search import SearchResult
from app.services.metrics_service import track_upstream

log = get_logger(__name__)

PROVIDER_NAME: Final[str] = "tavily"
_SEARCH_PATH: Final[str] = "/search"

#: Provider topics. Tavily indexes news and finance separately from the web.
_TOPIC_NEWS: Final[str] = "news"
_TOPIC_FINANCE: Final[str] = "finance"
_TOPIC_GENERAL: Final[str] = "general"

#: Our categories mapped onto the provider's topic parameter.
_TOPIC_BY_CATEGORY: Final[dict[SearchType, str]] = {
    SearchType.NEWS: _TOPIC_NEWS,
    SearchType.SPORTS: _TOPIC_NEWS,
    SearchType.FINANCE: _TOPIC_FINANCE,
}

#: Categories where a deeper crawl pays for itself.
_DEEP_CATEGORIES: Final[frozenset[SearchType]] = frozenset(
    {SearchType.MEDICAL, SearchType.SCIENCE, SearchType.PROGRAMMING}
)


@dataclass(frozen=True, slots=True)
class SearchProviderResponse:
    """A normalised answer from the search provider.

    Attributes:
        query: The query that was executed.
        results: Normalised results, in provider order.
        answer: The provider's own summary, when it supplied one.
        provider: Name of the provider that answered.
        latency_ms: Wall-clock duration of the call.
    """

    query: str
    results: list[SearchResult]
    answer: str | None = None
    provider: str = PROVIDER_NAME
    latency_ms: float = 0.0


class TavilyService:
    """Queries Tavily and normalises what comes back.

    The client is a process-wide singleton: it holds a connection pool, opened
    once at startup and closed at shutdown.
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
        self._initialised = True

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @property
    def is_available(self) -> bool:
        """Whether an API key is configured."""
        return self.settings.search_enabled

    @property
    def provider(self) -> str:
        """Name of the provider this service talks to."""
        return PROVIDER_NAME

    def connect(self) -> None:
        """Create the HTTP client. Idempotent."""
        if self._client is not None or not self.is_available:
            return
        self._client = build_client(
            base_url=self.settings.TAVILY_BASE_URL,
            timeout_seconds=self.settings.SEARCH_TIMEOUT_SECONDS,
            headers={
                "Authorization": f"Bearer {self.settings.SEARCH_API_KEY}",
                "Content-Type": "application/json",
                "User-Agent": self.settings.USER_AGENT,
            },
            config=self.settings,
        )
        log.info("Tavily client created (base_url={})", self.settings.TAVILY_BASE_URL)

    async def disconnect(self) -> None:
        """Close the HTTP client and release its connections."""
        if self._client is None:
            return
        await self._client.aclose()
        self._client = None
        log.info("Tavily client closed")

    @property
    def client(self) -> httpx.AsyncClient:
        """Return the live HTTP client.

        Raises:
            SearchUnavailableError: If no API key is configured.
        """
        if self._client is None:
            self.connect()
        if self._client is None:
            raise SearchUnavailableError()
        return self._client

    # ------------------------------------------------------------------
    # Searching
    # ------------------------------------------------------------------
    async def search(
        self,
        query: str,
        *,
        category: SearchType = SearchType.WEB,
        max_results: int | None = None,
        include_answer: bool = True,
        days: int | None = None,
    ) -> SearchProviderResponse:
        """Run one search and return the normalised results.

        Args:
            query: The search query.
            category: Topical category, used to pick the provider's topic and
                crawl depth.
            max_results: Number of results to request. Defaults to the
                configured maximum.
            include_answer: Whether to ask the provider for its own summary.
            days: Recency window for news searches, in days.

        Returns:
            The normalised provider response.

        Raises:
            SearchUnavailableError: If no API key is configured.
            SearchTimeoutError: If the provider did not answer in time.
            SearchRateLimitError: If the provider's rate limit was hit.
            SearchProviderError: If the provider rejected or failed the request.
        """
        payload = self._build_payload(
            query,
            category=category,
            max_results=max_results or self.settings.SEARCH_MAX_RESULTS,
            include_answer=include_answer,
            days=days,
        )
        started = time.perf_counter()

        try:
            async with track_upstream(UpstreamName.TAVILY):
                response = await self.client.post(_SEARCH_PATH, json=payload)
                response.raise_for_status()
                body: dict[str, Any] = response.json()
        except httpx.TimeoutException as exc:
            log.warning("Tavily timed out after {:.0f}ms", self._elapsed(started))
            raise SearchTimeoutError() from exc
        except httpx.HTTPStatusError as exc:
            self._raise_for_status(exc)
        except httpx.HTTPError as exc:
            log.error("Could not reach Tavily: {}", type(exc).__name__)
            raise SearchProviderError("The search service could not be reached.") from exc
        except ValueError as exc:  # malformed JSON
            log.error("Tavily returned a malformed body")
            raise SearchProviderError(
                "The search service returned an unreadable response."
            ) from exc

        latency_ms = self._elapsed(started)
        results = [
            normalised
            for item in body.get("results", [])
            if (normalised := self._to_result(item)) is not None
        ]

        log.info(
            "Tavily search ok (category={}, results={}, latency={:.0f}ms)",
            category.value,
            len(results),
            latency_ms,
        )
        return SearchProviderResponse(
            query=body.get("query") or query,
            results=results,
            answer=(body.get("answer") or None),
            provider=PROVIDER_NAME,
            latency_ms=latency_ms,
        )

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def health(self) -> dict[str, Any]:
        """Return a health report for the search provider."""
        report: dict[str, Any] = {"configured": self.is_available, "provider": PROVIDER_NAME}
        if not self.is_available:
            report["healthy"] = False
            return report

        started = time.perf_counter()
        try:
            await self.search("queryly health probe", max_results=1, include_answer=False)
            report["healthy"] = True
        except Exception as exc:
            log.warning("Tavily health probe failed: {}", type(exc).__name__)
            report["healthy"] = False
            report["error"] = type(exc).__name__
        report["latency_ms"] = self._elapsed(started)
        return report

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _build_payload(
        self,
        query: str,
        *,
        category: SearchType,
        max_results: int,
        include_answer: bool,
        days: int | None,
    ) -> dict[str, Any]:
        """Build the request body for one search."""
        topic = _TOPIC_BY_CATEGORY.get(category, _TOPIC_GENERAL)
        payload: dict[str, Any] = {
            "query": query,
            "max_results": max_results,
            "search_depth": "advanced" if category in _DEEP_CATEGORIES else "basic",
            "topic": topic,
            "include_answer": include_answer,
            "include_raw_content": False,
            "include_images": False,
        }
        if topic == _TOPIC_NEWS:
            payload["days"] = days or self.settings.SEARCH_NEWS_WINDOW_DAYS
        return payload

    def _to_result(self, item: dict[str, Any]) -> SearchResult | None:
        """Normalise one provider result, or drop it when unusable.

        Args:
            item: A raw result from the provider.

        Returns:
            The normalised result, or ``None`` when it carries no URL.
        """
        url = (item.get("url") or "").strip()
        if not url:
            return None

        snippet = (item.get("content") or "").strip()
        limit = self.settings.SEARCH_SNIPPET_MAX_CHARS
        return SearchResult(
            title=(item.get("title") or url).strip(),
            url=url,
            domain=_domain_of(url),
            snippet=snippet[:limit],
            published_at=_parse_published(item.get("published_date")),
            relevance=_clamp(item.get("score")),
            provider=PROVIDER_NAME,
        )

    @staticmethod
    def _elapsed(started: float) -> float:
        """Return milliseconds elapsed since ``started``."""
        return round((time.perf_counter() - started) * 1000, 2)

    @staticmethod
    def _raise_for_status(exc: httpx.HTTPStatusError) -> Any:
        """Translate an HTTP error status into an application error.

        Raises:
            SearchRateLimitError: On 429.
            SearchProviderError: On any other error status.
        """
        status_code = exc.response.status_code
        if status_code == httpx.codes.TOO_MANY_REQUESTS:
            retry_after = exc.response.headers.get("retry-after")
            log.warning("Tavily rate limited (retry_after={})", retry_after)
            raise SearchRateLimitError(
                headers={"Retry-After": retry_after} if retry_after else None
            ) from exc

        if status_code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            log.error("Tavily rejected the API key ({})", status_code)
            raise SearchProviderError("The search service credentials were rejected.") from exc

        log.error("Tavily returned {}: {}", status_code, exc.response.text[:200])
        raise SearchProviderError() from exc


def _domain_of(url: str) -> str:
    """Return the registrable host of a URL, without a ``www.`` prefix."""
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def _parse_published(value: Any) -> datetime | None:
    """Parse a provider publication date into an aware UTC datetime.

    News results carry an RFC 1123 date; other topics carry none. A date that
    cannot be parsed is treated as absent rather than failing the search.

    Args:
        value: The raw ``published_date`` field.

    Returns:
        The parsed timestamp, or ``None``.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _clamp(value: Any) -> float:
    """Return a provider score clamped to ``[0, 1]``, defaulting to ``0``."""
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


#: Process-wide Tavily service.
tavily_service: Final[TavilyService] = TavilyService()


def get_tavily_service() -> TavilyService:
    """Return the shared Tavily service."""
    return tavily_service


async def init_search() -> None:
    """Open the search client during application startup."""
    tavily_service.connect()


async def close_search() -> None:
    """Close the search client during application shutdown."""
    await tavily_service.disconnect()


__all__ = [
    "PROVIDER_NAME",
    "SearchProviderResponse",
    "TavilyService",
    "close_search",
    "get_tavily_service",
    "init_search",
    "tavily_service",
]
