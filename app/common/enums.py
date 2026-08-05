"""Enumerations shared by more than one layer of the application."""

from __future__ import annotations

from enum import StrEnum


class ServiceState(StrEnum):
    """Lifecycle state of a long-lived service or manager."""

    UNINITIALISED = "uninitialised"
    STARTING = "starting"
    READY = "ready"
    STOPPING = "stopping"
    STOPPED = "stopped"


class CacheNamespace(StrEnum):
    """Logical Redis namespaces reserved by the platform.

    Namespaces are declared centrally so keys never collide once feature
    modules start writing to the cache.
    """

    SYSTEM = "system"
    RATE_LIMIT = "ratelimit"
    SESSION = "session"
    SEARCH = "search"
    GEOCODING = "geocoding"
    BUSINESS = "business"
    CHAT = "chat"


class OrderDirection(StrEnum):
    """Generic ordering direction for repository queries."""

    ASC = "asc"
    DESC = "desc"


class MessageRole(StrEnum):
    """Author of a chat message, following the OpenAI-style role model."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class SearchType(StrEnum):
    """Kind of search recorded in a user's history.

    The first block is the topical taxonomy the web-search module classifies a
    query into; the rest predate it and are used by the other modules.
    """

    WEB = "web"
    NEWS = "news"
    TECHNOLOGY = "technology"
    PROGRAMMING = "programming"
    COMPANY = "company"
    PRODUCT = "product"
    MEDICAL = "medical"
    EDUCATION = "education"
    TRAVEL = "travel"
    FINANCE = "finance"
    SPORTS = "sports"
    SCIENCE = "science"

    CHAT = "chat"
    MAP = "map"
    BUSINESS = "business"
    PROPERTY = "property"
    HOTEL = "hotel"
    RESTAURANT = "restaurant"
    PLUMBER = "plumber"
    ELECTRICIAN = "electrician"
    OTHER = "other"

    @property
    def is_web_topic(self) -> bool:
        """Whether this category is one the web-search module classifies into."""
        return self in _WEB_SEARCH_TOPICS


#: Categories the web-search module may assign to a query.
_WEB_SEARCH_TOPICS: frozenset[SearchType] = frozenset(
    {
        SearchType.WEB,
        SearchType.NEWS,
        SearchType.TECHNOLOGY,
        SearchType.PROGRAMMING,
        SearchType.COMPANY,
        SearchType.PRODUCT,
        SearchType.MEDICAL,
        SearchType.EDUCATION,
        SearchType.TRAVEL,
        SearchType.FINANCE,
        SearchType.SPORTS,
        SearchType.SCIENCE,
    }
)


class FavoriteType(StrEnum):
    """Kind of entity a user has bookmarked."""

    BUSINESS = "business"
    PLACE = "place"
    PROPERTY = "property"
    HOTEL = "hotel"
    RESTAURANT = "restaurant"
    CONVERSATION = "conversation"
    SEARCH = "search"
    OTHER = "other"


class CacheProvider(StrEnum):
    """Upstream provider that produced a cached payload."""

    NOMINATIM = "nominatim"
    OVERPASS = "overpass"
    OPENSTREETMAP = "openstreetmap"
    TAVILY = "tavily"
    INTERNAL = "internal"


__all__ = [
    "CacheNamespace",
    "CacheProvider",
    "FavoriteType",
    "MessageRole",
    "OrderDirection",
    "SearchType",
    "ServiceState",
]
