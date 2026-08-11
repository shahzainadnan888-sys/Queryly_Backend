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

#: Length of the opaque, single-use token mailed for a password reset, in bytes
#: of entropy before URL-safe encoding.
OPAQUE_TOKEN_BYTES: Final[int] = 32
#: Column width holding the SHA-256 digest of an opaque or refresh token. The
#: raw token is never stored, so this is always a fixed-width hex digest.
TOKEN_HASH_LENGTH: Final[int] = 64
#: How long a mailed password-reset link stays usable.
PASSWORD_RESET_TTL_MINUTES: Final[int] = 30
#: Column width holding a recorded ``User-Agent``. Real ones rarely exceed 256
#: characters; anything longer is truncated rather than rejected.
USER_AGENT_MAX_LENGTH: Final[int] = 400

#: One-time codes mailed to confirm an address. Six digits is a million
#: possibilities — small enough that the attempt cap below, not the length, is
#: what makes it safe.
OTP_LENGTH: Final[int] = 6
#: How long a code stays valid.
OTP_TTL_MINUTES: Final[int] = 10
#: Wrong codes accepted against one issued code before it is burnt.
OTP_MAX_ATTEMPTS: Final[int] = 5
#: How long a caller must wait before asking for another code, so the endpoint
#: cannot be used to flood an inbox.
OTP_RESEND_COOLDOWN_SECONDS: Final[int] = 60
#: Codes an account may request per hour.
OTP_HOURLY_LIMIT: Final[int] = 6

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

#: Redis namespaces owned by the email module.
OTP_RATE_NAMESPACE: Final[str] = "otp:rate"
EMAIL_RATE_NAMESPACE: Final[str] = "email:rate"
#: Namespace holding the fingerprints of devices an account has signed in from,
#: so a familiar one does not raise a login alert every time.
DEVICE_NAMESPACE: Final[str] = "auth:devices"
#: How long a device stays familiar without being seen again.
DEVICE_TTL_SECONDS: Final[int] = 90 * 24 * 3600

# ----------------------------------------------------------------------
# Appearance and preferences
# ----------------------------------------------------------------------
#: Column width of a stored theme or accent identifier.
THEME_MAX_LENGTH: Final[int] = 20
ACCENT_COLOR_MAX_LENGTH: Final[int] = 20
#: Accent applied when a user has expressed no preference.
DEFAULT_ACCENT_COLOR: Final[str] = "indigo"
#: Accents the interface ships with. Stored as a plain string rather than a
#: database enum so that adding a colour is a deployment, not a migration.
SUPPORTED_ACCENT_COLORS: Final[tuple[str, ...]] = (
    "indigo",
    "violet",
    "blue",
    "cyan",
    "emerald",
    "amber",
    "orange",
    "rose",
    "slate",
)
#: Languages the interface is translated into.
SUPPORTED_LANGUAGES: Final[tuple[str, ...]] = ("en", "ur", "ar", "fr", "es")
#: Bounds applied to the saved default search radius, in metres.
MIN_SEARCH_RADIUS_METERS: Final[int] = 100
MAX_SEARCH_RADIUS_METERS: Final[int] = 50_000
DEFAULT_SEARCH_RADIUS_METERS: Final[int] = 5_000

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

#: Estimated cost is stored as ``NUMERIC(12, 6)``: six decimal places resolve a
#: single cheap completion, which fractions of a cent otherwise round away to
#: zero across millions of rows.
COST_PRECISION: Final[int] = 12
COST_SCALE: Final[int] = 6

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

    # Real estate and customer support
    PROPERTY_NOT_FOUND = "property_not_found"
    PROPERTY_UNAVAILABLE = "property_unavailable"
    PROPERTY_IMAGE_NOT_FOUND = "property_image_not_found"
    PROPERTY_IMAGE_LIMIT_REACHED = "property_image_limit_reached"
    VISIT_NOT_FOUND = "visit_not_found"
    VISIT_ALREADY_BOOKED = "visit_already_booked"
    INVALID_VISIT_SLOT = "invalid_visit_slot"
    TICKET_NOT_FOUND = "ticket_not_found"
    TICKET_CLOSED = "ticket_closed"
    REFUND_NOT_FOUND = "refund_not_found"
    COMPLAINT_NOT_FOUND = "complaint_not_found"

    # Platform features
    NOTIFICATION_NOT_FOUND = "notification_not_found"
    IMAGE_NOT_FOUND = "image_not_found"
    IMAGE_GENERATION_FAILED = "image_generation_failed"
    UNSUPPORTED_FILE_TYPE = "unsupported_file_type"
    UPLOAD_NOT_FOUND = "upload_not_found"


# ----------------------------------------------------------------------
# Real estate
# ----------------------------------------------------------------------
PROPERTY_TITLE_MAX_LENGTH: Final[int] = 255
PROPERTY_AREA_MAX_LENGTH: Final[int] = 120
OWNER_NAME_MAX_LENGTH: Final[int] = 120
PHONE_MAX_LENGTH: Final[int] = 32
CURRENCY_CODE_LENGTH: Final[int] = 3
#: Currency used when a listing names none. The first market is Pakistan.
DEFAULT_CURRENCY: Final[str] = "PKR"

#: Money is stored as ``NUMERIC(14, 2)``: fourteen digits covers a price in
#: rupees well past any plausible listing, and binary floats are never used for
#: an amount someone will be invoiced for.
MONEY_PRECISION: Final[int] = 14
MONEY_SCALE: Final[int] = 2

#: Bounds a listing is validated against, guarding against a misplaced digit.
MAX_BEDROOMS: Final[int] = 50
MAX_BATHROOMS: Final[int] = 50
MAX_PARKING_SPACES: Final[int] = 100
MAX_PROPERTY_AREA_SQFT: Final[int] = 10_000_000

#: How far ahead a viewing may be booked, and the notice required.
VISIT_MIN_LEAD_HOURS: Final[int] = 2
VISIT_MAX_ADVANCE_DAYS: Final[int] = 90

#: Prefix and width of a generated support-ticket reference, e.g. ``QRY-8F3A21``.
TICKET_NUMBER_PREFIX: Final[str] = "QRY"
TICKET_NUMBER_HEX_BYTES: Final[int] = 3
TICKET_NUMBER_MAX_LENGTH: Final[int] = 32
#: Attempts made to find an unused ticket reference before giving up. Each try
#: draws fresh entropy, so a second collision is already vanishingly unlikely.
TICKET_NUMBER_MAX_ATTEMPTS: Final[int] = 5

TICKET_SUBJECT_MAX_LENGTH: Final[int] = 255
#: Longest free-text body accepted on a ticket, complaint or refund reason.
SUPPORT_TEXT_MAX_LENGTH: Final[int] = 5_000

#: Mocked waiting time quoted when a conversation is escalated to a human.
ESCALATION_WAIT_MINUTES: Final[int] = 15

#: Weights blending the property ranking signals; they sum to 1.
PROPERTY_WEIGHT_BUDGET: Final[float] = 0.40
PROPERTY_WEIGHT_LOCATION: Final[float] = 0.25
PROPERTY_WEIGHT_ROOMS: Final[float] = 0.20
PROPERTY_WEIGHT_KEYWORDS: Final[float] = 0.15

#: How far above a stated budget a listing may sit and still be recommended.
#: A buyer quoting a round number is usually describing an approximation, so a
#: listing just over it is worth showing rather than silently dropping.
BUDGET_TOLERANCE: Final[float] = 0.10

#: Budget above which an unstated intent is read as buying rather than renting.
#: A sale price and a monthly rent are different units, so ranking both against
#: one budget makes the budget signal meaningless — a 130,000/month flat would
#: score full marks against a 40,000,000 purchase budget. No rent in these
#: cities reaches a million a month, so the split is unambiguous.
RENT_BUDGET_CEILING: Final[int] = 1_000_000

#: Number of recommendations returned when the caller names no limit.
DEFAULT_RECOMMENDATION_LIMIT: Final[int] = 5
MAX_RECOMMENDATION_LIMIT: Final[int] = 25

# ----------------------------------------------------------------------
# Notifications and activity
# ----------------------------------------------------------------------
NOTIFICATION_TITLE_MAX_LENGTH: Final[int] = 255
NOTIFICATION_MESSAGE_MAX_LENGTH: Final[int] = 2_000
NOTIFICATION_ICON_MAX_LENGTH: Final[int] = 64
ACTION_URL_MAX_LENGTH: Final[int] = 500
ACTIVITY_TITLE_MAX_LENGTH: Final[int] = 255
ACTIVITY_DESCRIPTION_MAX_LENGTH: Final[int] = 1_000

#: Redis namespace holding the cached unread-notification counter.
NOTIFICATION_COUNT_NAMESPACE: Final[str] = "notify:unread"
#: How long that counter is trusted before it is recomputed.
NOTIFICATION_COUNT_TTL_SECONDS: Final[int] = 300
#: Entries returned by the "recent activity" endpoint.
RECENT_ACTIVITY_LIMIT: Final[int] = 20

# ----------------------------------------------------------------------
# Uploads and image generation
# ----------------------------------------------------------------------
#: Storage folders, one per kind of upload.
ATTACHMENT_FOLDER: Final[str] = "attachments"
GENERATED_IMAGE_FOLDER: Final[str] = "generated-images"
TEMPORARY_FOLDER: Final[str] = "temporary"
PROPERTY_IMAGE_FOLDER: Final[str] = "properties"

#: Sub-folders a property's photographs are filed under, below
#: ``properties/{property_id}/``. The folder records the image's *role*, so a
#: promotion moves the file as well as flipping the flag and the layout never
#: contradicts the database.
PROPERTY_PRIMARY_SUBFOLDER: Final[str] = "primary"
PROPERTY_GALLERY_SUBFOLDER: Final[str] = "gallery"

#: Formats accepted as a property photograph. The same narrow set as an avatar:
#: these are photographs re-displayed in a listing card, so an animated GIF has
#: nothing to offer and a format nothing decodes has no business being served.
ALLOWED_PROPERTY_IMAGE_TYPES: Final[dict[str, str]] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

#: Largest photograph accepted for a listing. Wider than the platform default
#: because an estate-agent photograph is a large JPEG and rejecting it would
#: push people to re-encode by hand.
MAX_PROPERTY_IMAGE_SIZE_BYTES: Final[int] = 10 * 1024 * 1024
#: Most photographs one listing may hold, primary included.
MAX_PROPERTY_IMAGES: Final[int] = 30
#: Longest storage key retained for a property photograph.
STORAGE_KEY_MAX_LENGTH: Final[int] = 512
#: Longest alternative text accepted for a property photograph.
PROPERTY_IMAGE_ALT_MAX_LENGTH: Final[int] = 255

#: Image formats accepted as a chat attachment. Wider than the avatar set: an
#: avatar is re-encoded and displayed in a fixed frame, an attachment is not.
ALLOWED_ATTACHMENT_IMAGE_TYPES: Final[dict[str, str]] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

#: Document formats accepted as a chat attachment.
ALLOWED_DOCUMENT_TYPES: Final[dict[str, str]] = {
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}

#: Leading bytes identifying each accepted document format. As with images, the
#: declared content type is never trusted.
DOCUMENT_MAGIC_NUMBERS: Final[tuple[tuple[bytes, str], ...]] = (
    (b"%PDF-", "application/pdf"),
    (
        b"PK\x03\x04",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
)

#: Longest filename retained from an upload before it is truncated.
FILENAME_MAX_LENGTH: Final[int] = 255
#: Age at which an abandoned file in ``temporary/`` is swept away.
TEMPORARY_FILE_TTL_HOURS: Final[int] = 24

#: Bounds accepted for a generated image, in pixels.
MIN_IMAGE_DIMENSION: Final[int] = 128
MAX_IMAGE_DIMENSION: Final[int] = 2_048
DEFAULT_IMAGE_DIMENSION: Final[int] = 1_024
#: Longest prompt accepted by the image endpoints.
IMAGE_PROMPT_MAX_LENGTH: Final[int] = 2_000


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
    PROPERTIES = "Properties"
    VISITS = "Property Visits"
    SUPPORT = "Customer Support"
    COMPANY = "Company"
    NOTIFICATIONS = "Notifications"
    ACTIVITY = "Activity"
    UPLOADS = "Uploads"
    IMAGES = "Image Generation"
    SETTINGS = "Settings"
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
        "name": Tags.PROPERTIES.value,
        "description": (
            "The property catalogue: browsing, filtered search and "
            "budget-aware recommendations across the cities Queryly covers."
        ),
    },
    {
        "name": Tags.VISITS.value,
        "description": (
            "Scheduling, rescheduling and cancelling a viewing. A property "
            "holds one open visit per user at a time, so a double booking is "
            "rejected rather than silently duplicated."
        ),
    },
    {
        "name": Tags.SUPPORT.value,
        "description": (
            "Customer support: tickets, complaints, refund requests, "
            "escalation to a human agent, and the answered-questions library "
            "the assistant draws on."
        ),
    },
    {
        "name": Tags.COMPANY.value,
        "description": "Company profile, offices, working hours and services.",
    },
    {
        "name": Tags.NOTIFICATIONS.value,
        "description": (
            "The signed-in user's notification feed: unread counts, marking "
            "read and removing entries."
        ),
    },
    {
        "name": Tags.ACTIVITY.value,
        "description": "An audit timeline of the actions taken on an account.",
    },
    {
        "name": Tags.UPLOADS.value,
        "description": (
            "Local file storage for avatars and chat attachments. Every upload "
            "is validated by its bytes, not by the content type the client "
            "claims."
        ),
    },
    {
        "name": Tags.IMAGES.value,
        "description": (
            "AI image generation behind a provider abstraction, with the "
            "prompt, parameters and result recorded per user."
        ),
    },
    {
        "name": Tags.SETTINGS.value,
        "description": (
            "Interface and behaviour preferences, plus the safe subset of the "
            "deployment configuration a frontend needs at boot."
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
