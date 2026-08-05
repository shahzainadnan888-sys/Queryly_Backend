"""Application-wide constants shared across layers."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

# ----------------------------------------------------------------------
# HTTP headers
# ----------------------------------------------------------------------
REQUEST_ID_HEADER: Final[str] = "X-Request-ID"
CORRELATION_ID_HEADER: Final[str] = "X-Correlation-ID"
PROCESS_TIME_HEADER: Final[str] = "X-Process-Time-Ms"
API_VERSION_HEADER: Final[str] = "X-API-Version"

#: Headers hardened on every outgoing response.
SECURITY_HEADERS: Final[dict[str, str]] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=(), payment=()",
}

#: Sent only over HTTPS deployments (production).
HSTS_HEADER: Final[tuple[str, str]] = (
    "Strict-Transport-Security",
    "max-age=31536000; includeSubDomains",
)

#: Header names whose values must never reach the logs.
SENSITIVE_HEADERS: Final[frozenset[str]] = frozenset(
    {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
)

#: Paths excluded from access logging to keep probe noise out of the logs.
LOG_EXCLUDED_PATHS: Final[frozenset[str]] = frozenset(
    {"/favicon.ico", "/metrics", "/docs", "/redoc", "/openapi.json"}
)

# ----------------------------------------------------------------------
# Pagination
# ----------------------------------------------------------------------
DEFAULT_PAGE: Final[int] = 1
DEFAULT_PAGE_SIZE: Final[int] = 20
MIN_PAGE_SIZE: Final[int] = 1
MAX_PAGE_SIZE: Final[int] = 100

# ----------------------------------------------------------------------
# Sizes and limits
# ----------------------------------------------------------------------
GZIP_MINIMUM_SIZE: Final[int] = 1000
MAX_REQUEST_BODY_LOG_BYTES: Final[int] = 2048
SLOW_REQUEST_THRESHOLD_MS: Final[float] = 1000.0

# ----------------------------------------------------------------------
# Domain field limits
#
# Declared here — the layer every other layer may import — so that the ORM
# columns and the pydantic schemas can never drift apart.
# ----------------------------------------------------------------------
EMAIL_MAX_LENGTH: Final[int] = 320
USERNAME_MIN_LENGTH: Final[int] = 3
USERNAME_MAX_LENGTH: Final[int] = 50
PASSWORD_MIN_LENGTH: Final[int] = 8
PASSWORD_MAX_LENGTH: Final[int] = 128
PASSWORD_HASH_LENGTH: Final[int] = 255
FULL_NAME_MAX_LENGTH: Final[int] = 120

CONVERSATION_TITLE_MAX_LENGTH: Final[int] = 255
DEFAULT_CONVERSATION_TITLE: Final[str] = "New conversation"

MODEL_NAME_MAX_LENGTH: Final[int] = 100

SEARCH_QUERY_MAX_LENGTH: Final[int] = 500
BUSINESS_QUERY_MAX_LENGTH: Final[int] = 500

FAVORITE_TITLE_MAX_LENGTH: Final[int] = 255
EXTERNAL_ID_MAX_LENGTH: Final[int] = 255

NAME_PART_MAX_LENGTH: Final[int] = 60
BIO_MAX_LENGTH: Final[int] = 500
COUNTRY_MAX_LENGTH: Final[int] = 2
CITY_MAX_LENGTH: Final[int] = 100
TIMEZONE_MAX_LENGTH: Final[int] = 64
LANGUAGE_MAX_LENGTH: Final[int] = 10
PROFILE_PICTURE_KEY_MAX_LENGTH: Final[int] = 255

DEFAULT_TIMEZONE: Final[str] = "UTC"
DEFAULT_LANGUAGE: Final[str] = "en"

ADDRESS_MAX_LENGTH: Final[int] = 500
PROVIDER_MAX_LENGTH: Final[int] = 50
#: Length of the hexadecimal SHA-256 digests used as cache keys.
CACHE_KEY_LENGTH: Final[int] = 64

# ----------------------------------------------------------------------
# Coordinate bounds
# ----------------------------------------------------------------------
MIN_LATITUDE: Final[float] = -90.0
MAX_LATITUDE: Final[float] = 90.0
MIN_LONGITUDE: Final[float] = -180.0
MAX_LONGITUDE: Final[float] = 180.0
#: Decimal places stored for coordinates (≈ 0.11 m at the equator).
COORDINATE_PRECISION: Final[int] = 6

# ----------------------------------------------------------------------
# Authentication
# ----------------------------------------------------------------------
AUTH_HEADER: Final[str] = "Authorization"
BEARER_PREFIX: Final[str] = "Bearer"
#: ``WWW-Authenticate`` value returned with every 401 from a protected route.
WWW_AUTHENTICATE_BEARER: Final[str] = 'Bearer realm="queryly"'

#: Redis key namespaces owned by the authentication module. These name where
#: revocation state lives; they are not secrets.
REVOKED_TOKEN_NAMESPACE: Final[str] = "auth:revoked"  # noqa: S105
RESET_TOKEN_NAMESPACE: Final[str] = "auth:reset"  # noqa: S105

#: Minimum number of distinct character classes a password must contain.
PASSWORD_REQUIRED_CLASSES: Final[int] = 4
#: Argon2id parameters — OWASP's second recommended configuration.
ARGON2_TIME_COST: Final[int] = 3
ARGON2_MEMORY_COST_KIB: Final[int] = 65_536
ARGON2_PARALLELISM: Final[int] = 4
ARGON2_HASH_LENGTH: Final[int] = 32
ARGON2_SALT_LENGTH: Final[int] = 16

# ----------------------------------------------------------------------
# Uploads
# ----------------------------------------------------------------------
#: Image formats accepted for a profile picture, mapped to their extension.
ALLOWED_IMAGE_TYPES: Final[dict[str, str]] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

#: Leading bytes identifying each accepted format. The declared content type is
#: never trusted: the format is determined from the bytes themselves.
IMAGE_MAGIC_NUMBERS: Final[tuple[tuple[bytes, str], ...]] = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"RIFF", "image/webp"),
)

#: Number of leading bytes needed to identify an image format.
IMAGE_SNIFF_BYTES: Final[int] = 16
#: Chunk size used when streaming an upload to storage.
UPLOAD_CHUNK_SIZE: Final[int] = 64 * 1024
#: Storage folder holding profile pictures.
AVATAR_FOLDER: Final[str] = "avatars"

# ----------------------------------------------------------------------
# Maps and places
# ----------------------------------------------------------------------
#: Redis namespaces owned by the location module.
GEOCODE_CACHE_NAMESPACE: Final[str] = "geo:forward"
REVERSE_GEOCODE_CACHE_NAMESPACE: Final[str] = "geo:reverse"
NEARBY_CACHE_NAMESPACE: Final[str] = "geo:nearby"

#: Provider names recorded against cached rows and history entries.
NOMINATIM_PROVIDER: Final[str] = "nominatim"
OVERPASS_PROVIDER: Final[str] = "overpass"
OSM_PROVIDER: Final[str] = "openstreetmap"

#: Base URL used to build a human-viewable map link for a place.
OSM_ELEMENT_URL: Final[str] = "https://www.openstreetmap.org"
#: Zoom level used when linking to a coordinate rather than an element.
OSM_LINK_ZOOM: Final[int] = 18

#: Coordinates are rounded to this many decimals before they become a cache
#: key, so two callers a few metres apart share one cached answer (~11 m).
NEARBY_CACHE_PRECISION: Final[int] = 4
#: Reverse geocoding rounds the same way: within ~11 m the street address is
#: the same one.
REVERSE_CACHE_PRECISION: Final[int] = 4

#: Weights blending the place ranking signals; they sum to 1.
PLACE_WEIGHT_DISTANCE: Final[float] = 0.55
PLACE_WEIGHT_COMPLETENESS: Final[float] = 0.30
PLACE_WEIGHT_POPULARITY: Final[float] = 0.15

#: Server-sent event announcing the places an answer will use.
SSE_EVENT_PLACES: Final[str] = "places"

#: Ceiling the request schemas validate a radius against. The deployment's own
#: limit (``NEARBY_MAX_RADIUS_METERS``) is applied on top of it at search time,
#: so a schema constant is enough here and settings stay out of the schemas.
NEARBY_MAX_RADIUS_METERS_DEFAULT: Final[int] = 50_000

# ----------------------------------------------------------------------
# Web search
# ----------------------------------------------------------------------
#: Redis namespace holding cached provider responses.
SEARCH_CACHE_NAMESPACE: Final[str] = "search:results"
#: Redis namespace holding the short-lived locks that collapse duplicates.
SEARCH_LOCK_NAMESPACE: Final[str] = "search:lock"
#: Seconds a caller waits for an identical in-flight search before searching too.
SEARCH_LOCK_TTL_SECONDS: Final[int] = 30

#: Weights blending the three ranking signals; they sum to 1.
RANK_WEIGHT_RELEVANCE: Final[float] = 0.6
RANK_WEIGHT_FRESHNESS: Final[float] = 0.2
RANK_WEIGHT_AUTHORITY: Final[float] = 0.2

#: Domains whose answers carry more weight than an average page.
AUTHORITATIVE_DOMAIN_SUFFIXES: Final[tuple[str, ...]] = (
    ".gov",
    ".edu",
    ".int",
    ".ac.uk",
    ".gov.uk",
    ".who.int",
    ".nih.gov",
    ".nasa.gov",
    ".europa.eu",
)

#: Individual domains with a strong reputation in their field.
AUTHORITATIVE_DOMAINS: Final[frozenset[str]] = frozenset(
    {
        "arxiv.org",
        "bbc.com",
        "bbc.co.uk",
        "docs.python.org",
        "developer.mozilla.org",
        "github.com",
        "nature.com",
        "nytimes.com",
        "reuters.com",
        "sciencedirect.com",
        "stackoverflow.com",
        "wikipedia.org",
        "who.int",
        "apnews.com",
        "theguardian.com",
        "bloomberg.com",
        "ft.com",
        "mayoclinic.org",
        "nhs.uk",
    }
)

#: Domains that mostly aggregate other people's content.
LOW_AUTHORITY_DOMAINS: Final[frozenset[str]] = frozenset(
    {"pinterest.com", "quora.com", "answers.com", "ezinearticles.com", "blogspot.com"}
)

#: Server-sent event names unique to the search stream.
SSE_EVENT_DECISION: Final[str] = "decision"
SSE_EVENT_SOURCES: Final[str] = "sources"

# ----------------------------------------------------------------------
# AI chat
# ----------------------------------------------------------------------
#: Server-sent event names emitted by the streaming endpoint.
SSE_EVENT_START: Final[str] = "start"
SSE_EVENT_DELTA: Final[str] = "delta"
SSE_EVENT_DONE: Final[str] = "done"
SSE_EVENT_ERROR: Final[str] = "error"
#: Sentinel a client may watch for to know the stream is finished.
SSE_DONE_SENTINEL: Final[str] = "[DONE]"
SSE_MEDIA_TYPE: Final[str] = "text/event-stream"

#: Average characters per token, used only when the provider reports no usage.
CHARS_PER_TOKEN: Final[float] = 4.0
#: Tokens the provider adds per message for role and separator markers.
TOKENS_PER_MESSAGE_OVERHEAD: Final[int] = 4

# ----------------------------------------------------------------------
# Caching
# ----------------------------------------------------------------------
#: Redis namespace under which the reusable cache stores application payloads.
CACHE_NAMESPACE: Final[str] = "cache"
#: Namespace holding the per-scope version counters. Bumping a counter
#: invalidates every key that embeds it, which turns "forget everything about
#: this user" into one ``INCR`` rather than a ``SCAN`` over the keyspace.
CACHE_VERSION_NAMESPACE: Final[str] = "cachever"
#: How long a version counter survives without being touched. It only has to
#: outlive the entries that embed it, and those are far shorter-lived.
CACHE_VERSION_TTL_SECONDS: Final[int] = 30 * 24 * 3600
#: Marker written for a cached negative result, so "known to be absent" can be
#: told apart from "not cached". It is not valid JSON, so a stored payload can
#: never be mistaken for it.
CACHE_NULL_SENTINEL: Final[str] = "__queryly_null__"
#: Largest payload the cache will store. Bigger values are handed back to the
#: caller uncached rather than filling Redis with megabyte blobs.
CACHE_MAX_VALUE_BYTES: Final[int] = 512 * 1024


class CacheNamespace(StrEnum):
    """Logical groups of cached payloads.

    The namespace decides both where a key lives and which configured TTL it
    inherits, so a caller never has to name a TTL at the call site.
    """

    PROFILE = "profile"
    PUBLIC_PROFILE = "profile:public"
    ACCOUNT = "account"
    CONVERSATION = "conversation"
    CONVERSATION_LIST = "conversation:list"
    MESSAGE_LIST = "message:list"
    DASHBOARD = "dashboard"
    FAVORITES = "favorites"
    SEARCH_HISTORY = "search:history"
    LOCATION_HISTORY = "location:history"
    CHAT_COMPLETION = "chat:completion"
    HEALTH = "health"
    CONFIG = "config"


class CacheScope(StrEnum):
    """Things whose cached payloads are invalidated together."""

    USER = "user"
    CONVERSATION = "conversation"
    GLOBAL = "global"


# ----------------------------------------------------------------------
# Rate limiting
# ----------------------------------------------------------------------
#: Redis namespace holding the request counters.
RATE_LIMIT_NAMESPACE: Final[str] = "ratelimit"
#: Namespace holding the in-flight request guards that reject duplicates.
REQUEST_GUARD_NAMESPACE: Final[str] = "inflight"

#: Standard response headers describing the limit that applied.
RATE_LIMIT_LIMIT_HEADER: Final[str] = "X-RateLimit-Limit"
RATE_LIMIT_REMAINING_HEADER: Final[str] = "X-RateLimit-Remaining"
RATE_LIMIT_RESET_HEADER: Final[str] = "X-RateLimit-Reset"
RETRY_AFTER_HEADER: Final[str] = "Retry-After"

#: Paths never rate limited: probes and documentation must stay reachable
#: precisely when the service is under pressure.
RATE_LIMIT_EXEMPT_PATHS: Final[frozenset[str]] = frozenset(
    {
        "/",
        "/favicon.ico",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/v1/health",
        "/api/v1/health/live",
        "/api/v1/health/ready",
        "/api/v1/system/health",
    }
)


class RateLimitWindow(StrEnum):
    """Windows a limit is counted over."""

    MINUTE = "minute"
    HOUR = "hour"


#: Length of each window, in seconds.
RATE_LIMIT_WINDOW_SECONDS: Final[dict[RateLimitWindow, int]] = {
    RateLimitWindow.MINUTE: 60,
    RateLimitWindow.HOUR: 3600,
}


class RateLimitSubject(StrEnum):
    """What a limit is counted against."""

    USER = "user"
    IP = "ip"


# ----------------------------------------------------------------------
# Metrics
# ----------------------------------------------------------------------
#: Upstreams whose latency is tracked separately.
class UpstreamName(StrEnum):
    """External services whose call latency is measured."""

    GROQ = "groq"
    TAVILY = "tavily"
    NOMINATIM = "nominatim"
    OVERPASS = "overpass"
    DATABASE = "database"
    REDIS = "redis"


#: Duration buckets, in milliseconds, used to summarise response times without
#: keeping every sample. The last bucket is unbounded.
LATENCY_BUCKETS_MS: Final[tuple[float, ...]] = (
    5.0,
    10.0,
    25.0,
    50.0,
    100.0,
    250.0,
    500.0,
    1000.0,
    2500.0,
    5000.0,
    10000.0,
)

#: Most recent slow requests kept for inspection.
SLOW_REQUEST_SAMPLE_SIZE: Final[int] = 20
#: Endpoints tracked individually before the rest fold into ``other``.
METRICS_MAX_TRACKED_ENDPOINTS: Final[int] = 100


# ----------------------------------------------------------------------
# Background maintenance
# ----------------------------------------------------------------------
class MaintenanceTask(StrEnum):
    """Housekeeping jobs run in the background."""

    CONVERSATIONS = "conversations"
    EXPIRED_CACHE = "expired_cache"
    SEARCH_HISTORY = "search_history"
    LOGS = "logs"
    TEMPORARY_FILES = "temporary_files"


#: Rows deleted per statement by a cleanup job, so one job cannot hold a long
#: write transaction open against the whole table.
MAINTENANCE_BATCH_SIZE: Final[int] = 500
#: Redis namespace holding the lock that keeps two workers from running the
#: same cleanup at once.
MAINTENANCE_LOCK_NAMESPACE: Final[str] = "maintenance:lock"
MAINTENANCE_LOCK_TTL_SECONDS: Final[int] = 300

# ----------------------------------------------------------------------
# Default messages
# ----------------------------------------------------------------------
DEFAULT_SUCCESS_MESSAGE: Final[str] = "Request completed successfully."
DEFAULT_ERROR_MESSAGE: Final[str] = "An unexpected error occurred."


class HealthStatus(StrEnum):
    """Aggregate or per-component health state."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"


class ComponentName(StrEnum):
    """Infrastructure components covered by the health checks."""

    APPLICATION = "application"
    DATABASE = "database"
    REDIS = "redis"


class ErrorCode(StrEnum):
    """Machine-readable error codes returned in error envelopes."""

    BAD_REQUEST = "bad_request"
    VALIDATION_ERROR = "validation_error"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    RATE_LIMITED = "rate_limited"
    UNPROCESSABLE = "unprocessable_entity"
    INTERNAL_ERROR = "internal_error"
    SERVICE_UNAVAILABLE = "service_unavailable"
    DATABASE_ERROR = "database_error"
    CACHE_ERROR = "cache_error"
    EXTERNAL_SERVICE_ERROR = "external_service_error"

    # Authentication and authorisation
    INVALID_CREDENTIALS = "invalid_credentials"
    USER_ALREADY_EXISTS = "user_already_exists"
    USER_NOT_FOUND = "user_not_found"
    # These are error codes returned to clients, not credentials.
    WEAK_PASSWORD = "weak_password"  # noqa: S105
    INVALID_TOKEN = "invalid_token"  # noqa: S105
    EXPIRED_TOKEN = "expired_token"  # noqa: S105
    REVOKED_TOKEN = "revoked_token"  # noqa: S105
    INACTIVE_USER = "inactive_user"

    # Uploads
    INVALID_IMAGE = "invalid_image"
    FILE_TOO_LARGE = "file_too_large"

    # Web search
    SEARCH_PROVIDER_ERROR = "search_provider_error"
    SEARCH_TIMEOUT = "search_timeout"
    SEARCH_RATE_LIMITED = "search_rate_limited"
    SEARCH_UNAVAILABLE = "search_unavailable"
    NO_SEARCH_RESULTS = "no_search_results"

    # Maps and places
    GEOCODING_ERROR = "geocoding_error"
    GEOCODING_TIMEOUT = "geocoding_timeout"
    GEOCODING_RATE_LIMITED = "geocoding_rate_limited"
    PLACES_ERROR = "places_error"
    PLACES_TIMEOUT = "places_timeout"
    LOCATION_REQUIRED = "location_required"
    LOCATION_NOT_FOUND = "location_not_found"
    NO_PLACES_FOUND = "no_places_found"
    MAPS_UNAVAILABLE = "maps_unavailable"

    # AI chat
    CONVERSATION_NOT_FOUND = "conversation_not_found"
    AI_PROVIDER_ERROR = "ai_provider_error"
    AI_TIMEOUT = "ai_timeout"
    AI_RATE_LIMITED = "ai_rate_limited"
    AI_UNAVAILABLE = "ai_unavailable"

    # Traffic management
    TOO_MANY_REQUESTS = "too_many_requests"
    DUPLICATE_REQUEST = "duplicate_request"
    MAINTENANCE_FAILED = "maintenance_failed"


class Tags(StrEnum):
    """OpenAPI tags used to group the documented routes."""

    SYSTEM = "System"
    HEALTH = "Health"
    META = "Meta"
    AUTH = "Authentication"
    USERS = "Users"
    ADMIN = "Administration"
    CHAT = "AI Chat"
    SEARCH = "Web Search"
    LOCATION = "Maps & Places"
    FAVORITES = "Favourites"
    DASHBOARD = "Dashboard"
    OPERATIONS = "Operations"


#: OpenAPI tag metadata rendered by Swagger UI.
OPENAPI_TAGS: Final[list[dict[str, str]]] = [
    {
        "name": Tags.SYSTEM.value,
        "description": "Service entrypoints and platform-level information.",
    },
    {
        "name": Tags.HEALTH.value,
        "description": "Liveness and readiness probes for the API, database and cache.",
    },
    {
        "name": Tags.META.value,
        "description": "Build, version and runtime metadata.",
    },
    {
        "name": Tags.AUTH.value,
        "description": (
            "Registration, sign-in, token lifecycle and password management. "
            "Protected endpoints expect an `Authorization: Bearer <access token>` header."
        ),
    },
    {
        "name": Tags.USERS.value,
        "description": (
            "Profile and account management for the signed-in user, plus the "
            "public profile other users may read."
        ),
    },
    {
        "name": Tags.ADMIN.value,
        "description": "Account administration; restricted to superusers.",
    },
    {
        "name": Tags.LOCATION.value,
        "description": (
            "Geocoding, reverse geocoding and nearby place search over "
            "OpenStreetMap: Nominatim resolves addresses, Overpass finds "
            "businesses around a point. The assistant recognises when a message "
            "needs a nearby place and asks for a location only when it has none."
        ),
    },
    {
        "name": Tags.SEARCH.value,
        "description": (
            "AI-powered web search. The assistant decides for itself whether a "
            "question needs the live web, searches only when it does, and "
            "answers from the retrieved sources."
        ),
    },
    {
        "name": Tags.CHAT.value,
        "description": (
            "Conversational AI backed by Groq: send a message and receive a "
            "completion, either in one response or streamed token by token, "
            "with the whole exchange persisted as a conversation."
        ),
    },
    {
        "name": Tags.FAVORITES.value,
        "description": (
            "Saving what matters: businesses and places, searches worth "
            "repeating, conversations worth returning to, properties, hotels "
            "and restaurants. A favourite stores which entity was saved, not a "
            "copy of it."
        ),
    },
    {
        "name": Tags.DASHBOARD.value,
        "description": (
            "One request answering what the signed-in user has been doing: "
            "chat and search activity, saved items, model usage and a recent "
            "activity feed."
        ),
    },
    {
        "name": Tags.OPERATIONS.value,
        "description": (
            "Runtime telemetry and housekeeping: request and cache counters, "
            "upstream latency, a deep health report, and the background "
            "maintenance jobs. Every route here is restricted to superusers "
            "apart from the health report, which orchestrators must reach."
        ),
    },
]
