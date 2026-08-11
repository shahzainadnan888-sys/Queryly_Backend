"""Application configuration.

All runtime configuration is sourced from environment variables (optionally
loaded from a local ``.env`` file) and validated once at import time through a
cached :class:`Settings` singleton.
"""

from __future__ import annotations

import json
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Final, Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app import __version__
from app.core.constants import SLOW_REQUEST_THRESHOLD_MS

BASE_DIR: Final[Path] = Path(__file__).resolve().parents[2]
ENV_FILE: Final[Path] = BASE_DIR / ".env"

#: Query parameters understood by ``libpq`` but rejected by ``asyncpg``.
_UNSUPPORTED_PG_QUERY_PARAMS: Final[frozenset[str]] = frozenset(
    {"sslmode", "channel_binding", "gssencmode", "target_session_attrs"}
)

#: Values of ``sslmode`` that require an encrypted connection.
_SSL_REQUIRED_MODES: Final[frozenset[str]] = frozenset(
    {"require", "verify-ca", "verify-full", "prefer", "allow"}
)

#: Redis hosts that only accept TLS connections.
_TLS_ONLY_REDIS_SUFFIXES: Final[tuple[str, ...]] = (".upstash.io",)

#: Minimum HMAC key length for HS256, per RFC 7518 §3.2.
MIN_SIGNING_KEY_LENGTH: Final[int] = 32


class AppEnv(StrEnum):
    """Deployment environment the application is running in."""

    DEVELOPMENT = "development"
    STAGING = "staging"
    TESTING = "testing"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """Strongly typed application settings loaded from the environment."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------
    # Application
    # ------------------------------------------------------------------
    APP_NAME: str = "Queryly"
    APP_ENV: AppEnv = AppEnv.DEVELOPMENT
    APP_VERSION: str = __version__
    DEBUG: bool = False
    #: Serve ``/docs``, ``/redoc`` and ``/openapi.json``. Unset means "decide
    #: from the environment", which is off in production and on elsewhere; set
    #: it to override that either way. Kept separate from :attr:`DEBUG` because
    #: publishing an API reference and returning tracebacks to clients are
    #: different decisions, and only one of them is ever safe in production.
    DOCS_ENABLED: bool | None = None
    API_V1_PREFIX: str = "/api/v1"
    # Containers publish on every interface; the network boundary is the
    # orchestrator's job, not the process's.
    HOST: str = "0.0.0.0"  # noqa: S104
    PORT: int = 8000

    # ------------------------------------------------------------------
    # Security: signing keys, token lifetimes and origin policy
    # ------------------------------------------------------------------
    SECRET_KEY: str = Field(min_length=8)
    JWT_SECRET: str | None = None
    JWT_ALGORITHM: str = "HS256"
    JWT_ISSUER: str = "queryly"
    JWT_AUDIENCE: str = "queryly-api"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=30, gt=0)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=30, gt=0)
    RESET_TOKEN_EXPIRE_MINUTES: int = Field(default=30, gt=0)
    #: Leeway, in seconds, tolerated when validating ``exp``/``nbf``.
    JWT_LEEWAY_SECONDS: int = Field(default=10, ge=0)

    # ``NoDecode`` on both lists, so the validator below sees the raw string.
    # Without it pydantic-settings JSON-decodes a list field straight from the
    # environment and raises before any validator runs — which made the
    # comma-separated form these are documented to accept fail outright, but
    # only when the value arrived as a real environment variable rather than
    # from the default. That is precisely the deployed case.
    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["*"])
    CORS_ALLOW_CREDENTIALS: bool = True
    ALLOWED_HOSTS: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["*"])

    # ------------------------------------------------------------------
    # Database
    # ------------------------------------------------------------------
    DATABASE_URL: str
    DB_ECHO: bool = False
    DB_POOL_SIZE: int = Field(default=10, ge=1)
    DB_MAX_OVERFLOW: int = Field(default=20, ge=0)
    DB_POOL_TIMEOUT: int = Field(default=30, gt=0)
    DB_POOL_RECYCLE: int = Field(default=1800, gt=0)
    DB_CONNECT_TIMEOUT: int = Field(default=10, gt=0)
    DB_COMMAND_TIMEOUT: int = Field(default=30, gt=0)

    # ------------------------------------------------------------------
    # Redis
    # ------------------------------------------------------------------
    REDIS_URL: str
    REDIS_MAX_CONNECTIONS: int = Field(default=20, ge=1)
    REDIS_SOCKET_TIMEOUT: int = Field(default=5, gt=0)
    REDIS_SOCKET_CONNECT_TIMEOUT: int = Field(default=5, gt=0)
    REDIS_KEY_PREFIX: str = "queryly"

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------
    LOG_LEVEL: str = "INFO"
    LOG_DIR: Path = BASE_DIR / "logs"
    LOG_ROTATION: str = "00:00"
    LOG_RETENTION: str = "30 days"
    LOG_COMPRESSION: str = "zip"
    LOG_SERIALIZE: bool = False
    LOG_TO_FILE: bool = True

    # ------------------------------------------------------------------
    # External provider credentials and endpoints
    # ------------------------------------------------------------------
    GROQ_API_KEY: str | None = None
    #: Tavily credential. ``TAVILY_API_KEY`` is the name the provider itself
    #: uses and the one a deployment is most likely to set; the neutral
    #: spelling is kept so the search module never has to name its vendor.
    SEARCH_API_KEY: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SEARCH_API_KEY", "TAVILY_API_KEY"),
    )
    MAP_PROVIDER: str = "openstreetmap"
    GEOCODING_PROVIDER: str = "nominatim"
    BUSINESS_SEARCH_PROVIDER: str = "overpass"
    NOMINATIM_BASE_URL: str = "https://nominatim.openstreetmap.org"
    OVERPASS_API_URL: str = "https://overpass-api.de/api/interpreter"
    USER_AGENT: str = "Queryly/1.0"

    # ------------------------------------------------------------------
    # AI chat (Groq)
    # ------------------------------------------------------------------
    GROQ_BASE_URL: str | None = None
    GROQ_MODEL: str = "llama-3.3-70b-versatile"
    GROQ_TEMPERATURE: float = Field(default=0.7, ge=0.0, le=2.0)
    GROQ_MAX_TOKENS: int = Field(default=1024, gt=0, le=32_768)
    GROQ_TOP_P: float = Field(default=1.0, gt=0.0, le=1.0)
    GROQ_TIMEOUT_SECONDS: float = Field(default=60.0, gt=0)
    GROQ_MAX_RETRIES: int = Field(default=2, ge=0, le=5)
    GROQ_STREAMING_ENABLED: bool = True

    #: Number of past messages replayed as context on each turn.
    CHAT_CONTEXT_MESSAGE_LIMIT: int = Field(default=20, ge=2, le=200)
    #: Longest single message a user may send.
    CHAT_MAX_MESSAGE_LENGTH: int = Field(default=8_000, gt=0)
    #: Characters of the first user message used to title a new conversation.
    CHAT_TITLE_LENGTH: int = Field(default=60, ge=10, le=255)

    # ------------------------------------------------------------------
    # Web search (Tavily)
    # ------------------------------------------------------------------
    TAVILY_BASE_URL: str = "https://api.tavily.com"
    SEARCH_MAX_RESULTS: int = Field(default=6, ge=1, le=20)
    SEARCH_TIMEOUT_SECONDS: float = Field(default=20.0, gt=0)
    SEARCH_MAX_RETRIES: int = Field(default=1, ge=0, le=5)
    SEARCH_CACHE_TTL_SECONDS: int = Field(default=900, gt=0)
    SEARCH_NEWS_CACHE_TTL_SECONDS: int = Field(default=300, gt=0)
    SEARCH_STREAMING_ENABLED: bool = True
    #: Small, fast model used only to classify intent.
    SEARCH_DECISION_MODEL: str = "llama-3.1-8b-instant"
    #: Model that writes the grounded answer; falls back to the chat model.
    SEARCH_ANSWER_MODEL: str | None = None
    #: Results scoring below this are dropped before ranking.
    SEARCH_MIN_SCORE: float = Field(default=0.3, ge=0.0, le=1.0)
    #: Characters of each result's snippet kept in the prompt.
    SEARCH_SNIPPET_MAX_CHARS: int = Field(default=600, ge=100, le=4000)
    #: How recent a news result must be, in days, to count as fresh.
    SEARCH_NEWS_WINDOW_DAYS: int = Field(default=7, ge=1, le=365)

    # ------------------------------------------------------------------
    # Maps, geocoding and nearby places (OpenStreetMap)
    # ------------------------------------------------------------------
    NOMINATIM_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0)
    OVERPASS_TIMEOUT_SECONDS: float = Field(default=45.0, gt=0)
    #: Nominatim's usage policy allows at most one request per second from an
    #: application; this is the minimum gap the client enforces.
    NOMINATIM_MIN_INTERVAL_SECONDS: float = Field(default=1.0, ge=0.0)
    #: Server-side budget handed to Overpass in the query header.
    OVERPASS_QUERY_TIMEOUT_SECONDS: int = Field(default=25, gt=0, le=180)

    GEOCODE_CACHE_TTL_SECONDS: int = Field(default=30 * 24 * 3600, gt=0)
    REVERSE_GEOCODE_CACHE_TTL_SECONDS: int = Field(default=7 * 24 * 3600, gt=0)
    NEARBY_CACHE_TTL_SECONDS: int = Field(default=3600, gt=0)

    NEARBY_DEFAULT_RADIUS_METERS: int = Field(default=3_000, ge=50, le=50_000)
    NEARBY_MAX_RADIUS_METERS: int = Field(default=25_000, ge=100, le=100_000)
    NEARBY_MAX_RESULTS: int = Field(default=20, ge=1, le=100)
    #: Places returned to the model; the client may receive more.
    NEARBY_PROMPT_RESULTS: int = Field(default=6, ge=1, le=20)

    # ------------------------------------------------------------------
    # Media uploads
    # ------------------------------------------------------------------
    #: Root of the local file store. ``UPLOAD_DIR`` is accepted as an alias so
    #: a deployment can use either spelling.
    MEDIA_ROOT: Path = Field(
        default=BASE_DIR / "media",
        validation_alias=AliasChoices("MEDIA_ROOT", "UPLOAD_DIR"),
    )
    MEDIA_URL_PREFIX: str = "/media"
    #: Largest upload accepted, in bytes. ``MAX_UPLOAD_SIZE_MB`` is the more
    #: natural thing to write in an environment file, so it is accepted too and
    #: converted below — one setting, two ways to express it, no chance of the
    #: two disagreeing.
    MAX_UPLOAD_SIZE_BYTES: int = Field(default=5 * 1024 * 1024, gt=0)
    MAX_UPLOAD_SIZE_MB: int | None = Field(
        default=None,
        gt=0,
        description="Convenience spelling; overrides MAX_UPLOAD_SIZE_BYTES when set.",
    )

    # ------------------------------------------------------------------
    # Email delivery
    #
    # Two transports are supported and the choice is made by what is
    # configured rather than by a mode switch: Mailjet when it has a key pair,
    # Resend otherwise. One provider per deployment — a fallback chain would
    # mean a message silently going out from whichever sender happened to be
    # reachable, and a recipient cannot tell those apart from a spoof.
    # ------------------------------------------------------------------
    #: Mailjet credentials. Both halves are required: the API opens with basic
    #: auth over the pair, so one without the other is the same as neither.
    MAILJET_API_KEY: str | None = None
    MAILJET_SECRET_KEY: str | None = None
    #: Address every message is sent from. Mailjet refuses to send from an
    #: address that has not been validated in the account, so this cannot be
    #: pointed anywhere convenient.
    MAILJET_FROM_EMAIL: str = "no-reply@queryly.pk"
    MAILJET_FROM_NAME: str = "Queryly"
    #: Send API version. ``v3.1`` is the current one and the only one whose
    #: payload shape this client builds.
    MAILJET_API_VERSION: str = "v3.1"
    MAILJET_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0)

    RESEND_API_KEY: str | None = None
    RESEND_BASE_URL: str = "https://api.resend.com"
    #: Address every message is sent from. Resend's shared sandbox sender
    #: (``onboarding@resend.dev``) only delivers to the account owner's own
    #: address — verify a domain and change this before real users exist.
    RESEND_FROM_EMAIL: str = "onboarding@resend.dev"
    RESEND_FROM_NAME: str = "Queryly"
    RESEND_REPLY_TO: str | None = None
    RESEND_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0)
    #: Attempts made for a send that fails for a retryable reason. A 4xx is
    #: never retried — a rejected address stays rejected however often it is
    #: presented.
    EMAIL_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=10)
    EMAIL_RETRY_BACKOFF_SECONDS: float = Field(default=2.0, gt=0)
    #: Master switch. With it off, messages are rendered and logged but never
    #: handed to a provider — what a test suite and a local environment want.
    EMAIL_ENABLED: bool = True
    #: Support address. Printed in every footer **and** the inbox every new
    #: support ticket is announced to, so changing it re-points the admin
    #: notification with it — which is the point of it being one setting.
    SUPPORT_EMAIL: str = "support@queryly.pk"

    # ------------------------------------------------------------------
    # Re-engagement
    # ------------------------------------------------------------------
    #: Idle hours before a "come back" message is considered.
    COME_BACK_AFTER_HOURS: int = Field(default=18, ge=1)
    #: Idle days before a "we miss you" message is considered.
    MISS_YOU_AFTER_DAYS: int = Field(default=7, ge=1)
    #: Days that must pass before the same re-engagement message is sent to
    #: the same person again. This is the anti-spam guarantee.
    REENGAGEMENT_COOLDOWN_DAYS: int = Field(default=14, ge=1)
    #: Largest number of recipients one re-engagement run will contact, so a
    #: misconfigured cron cannot mail the entire user base repeatedly.
    REENGAGEMENT_BATCH_LIMIT: int = Field(default=200, ge=1)

    # ------------------------------------------------------------------
    # Frontend
    # ------------------------------------------------------------------
    #: Base URL of the web client. Used to build the links mailed for a
    #: password reset and an email confirmation, so it must be the address a
    #: user's browser can actually reach — not the API's own origin.
    FRONTEND_URL: str = "http://localhost:3000"

    #: Public base URL of this API, used to absolutise a stored file's path
    #: where a relative one would not resolve — an ``<img>`` in an email is
    #: read by a mail client that has no notion of this server's origin. Only
    #: needed while files are served from the local media mount; an object
    #: store returns absolute URLs of its own.
    PUBLIC_BASE_URL: str = "http://localhost:8000"

    # ------------------------------------------------------------------
    # Outbound HTTP defaults
    #
    # The shorter ``HTTP_TIMEOUT`` / ``MAX_HTTP_CONNECTIONS`` spellings are
    # accepted as aliases so a deployment can use either name.
    # ------------------------------------------------------------------
    HTTP_TIMEOUT_SECONDS: float = Field(
        default=15.0,
        gt=0,
        validation_alias=AliasChoices("HTTP_TIMEOUT_SECONDS", "HTTP_TIMEOUT"),
    )
    HTTP_MAX_CONNECTIONS: int = Field(
        default=100,
        ge=1,
        validation_alias=AliasChoices("HTTP_MAX_CONNECTIONS", "MAX_HTTP_CONNECTIONS"),
    )
    #: Connections kept open between calls. Re-using a warm TLS connection is
    #: the single biggest win available on an outbound request.
    HTTP_MAX_KEEPALIVE_CONNECTIONS: int = Field(default=20, ge=1)
    HTTP_KEEPALIVE_EXPIRY_SECONDS: float = Field(default=30.0, gt=0)
    #: Transport-level retries for connection failures. Only idempotent
    #: connection errors are retried; a response that arrived is never replayed.
    HTTP_CONNECT_RETRIES: int = Field(default=2, ge=0, le=5)

    # ------------------------------------------------------------------
    # Caching
    # ------------------------------------------------------------------
    CACHE_ENABLED: bool = True
    CACHE_DEFAULT_TTL_SECONDS: int = Field(
        default=300,
        gt=0,
        validation_alias=AliasChoices(
            "CACHE_DEFAULT_TTL_SECONDS",
            "CACHE_DEFAULT_TTL",
            # The name this knob had before the cache became a first-class
            # service. Still honoured so an existing deployment keeps working.
            "REDIS_DEFAULT_TTL_SECONDS",
        ),
    )
    PROFILE_CACHE_TTL_SECONDS: int = Field(default=120, gt=0)
    CONVERSATION_CACHE_TTL_SECONDS: int = Field(default=60, gt=0)
    HISTORY_CACHE_TTL_SECONDS: int = Field(default=60, gt=0)
    HEALTH_CACHE_TTL_SECONDS: int = Field(default=10, gt=0)
    CONFIG_CACHE_TTL_SECONDS: int = Field(default=300, gt=0)
    #: Default lifetime for location payloads that have no more specific TTL.
    LOCATION_CACHE_TTL_SECONDS: int = Field(
        default=3600,
        gt=0,
        validation_alias=AliasChoices("LOCATION_CACHE_TTL_SECONDS", "LOCATION_CACHE_TTL"),
    )
    #: Caching a model's answer is off by default: two users asking the same
    #: question usually want two answers, and a conversation is stateful.
    CHAT_CACHE_ENABLED: bool = False
    CHAT_CACHE_TTL_SECONDS: int = Field(
        default=300,
        gt=0,
        validation_alias=AliasChoices("CHAT_CACHE_TTL_SECONDS", "CHAT_CACHE_TTL"),
    )

    # ------------------------------------------------------------------
    # Rate limiting
    # ------------------------------------------------------------------
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_PER_MINUTE: int = Field(default=120, gt=0)
    RATE_LIMIT_PER_HOUR: int = Field(default=3_000, gt=0)
    #: Tighter allowances for the endpoints that cost an upstream call.
    RATE_LIMIT_AI_PER_MINUTE: int = Field(default=20, gt=0)
    RATE_LIMIT_AI_PER_HOUR: int = Field(default=300, gt=0)
    #: Anonymous callers share an address far more often than signed-in ones,
    #: so an unauthenticated request costs less of the per-address budget.
    RATE_LIMIT_TRUST_PROXY_HEADERS: bool = False
    #: Seconds an identical in-flight request is rejected as a duplicate.
    DUPLICATE_REQUEST_TTL_SECONDS: int = Field(default=30, gt=0)
    REQUEST_DEDUPLICATION_ENABLED: bool = True

    # ------------------------------------------------------------------
    # Monitoring
    # ------------------------------------------------------------------
    METRICS_ENABLED: bool = True
    #: Requests at or above this duration are counted, logged and sampled as
    #: slow. One threshold serves the access log and the metrics, so the two
    #: can never disagree about what "slow" means.
    SLOW_REQUEST_MS: float = Field(default=SLOW_REQUEST_THRESHOLD_MS, gt=0)
    #: Database statements at or above this duration are logged.
    SLOW_QUERY_MS: float = Field(default=250.0, gt=0)

    # ------------------------------------------------------------------
    # Background maintenance
    # ------------------------------------------------------------------
    #: Empty conversations older than this are removed; a thread nobody wrote
    #: to is an abandoned draft, not history worth keeping.
    EMPTY_CONVERSATION_RETENTION_HOURS: int = Field(default=24, gt=0)
    #: Conversations untouched for this long are removed. ``0`` keeps them
    #: forever, which is the default: a user's transcript is their data.
    CONVERSATION_RETENTION_DAYS: int = Field(default=0, ge=0)
    SEARCH_HISTORY_RETENTION_DAYS: int = Field(default=90, ge=0)
    LOG_RETENTION_DAYS: int = Field(default=30, ge=0)
    TEMP_FILE_RETENTION_HOURS: int = Field(default=24, gt=0)

    # ------------------------------------------------------------------
    # Validators
    # ------------------------------------------------------------------
    @field_validator("CORS_ORIGINS", "ALLOWED_HOSTS", mode="before")
    @classmethod
    def _split_csv(cls, value: Any) -> Any:
        """Accept either a JSON array or a comma-separated string.

        Both forms are parsed here rather than left to pydantic-settings: the
        fields are marked ``NoDecode`` so that a comma-separated value — the
        form the example environment file documents — reaches this validator
        instead of failing an upstream JSON decode.
        """
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                try:
                    return json.loads(stripped)
                except json.JSONDecodeError as error:
                    raise ValueError(
                        f"expected a JSON array or a comma-separated list: {error}"
                    ) from error
            return [item.strip() for item in stripped.split(",") if item.strip()]
        return value

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _upper_log_level(cls, value: Any) -> Any:
        """Normalise the log level to the upper-case Loguru name."""
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _require_strong_signing_key(self) -> Self:
        """Refuse to start in production with a weak JWT signing key.

        RFC 7518 §3.2 requires an HMAC key at least as long as the hash output,
        so HS256 needs 32 bytes. Shorter keys are tolerated in development to
        keep local setup easy, but never in production.

        Raises:
            ValueError: If the production signing key is too short.
        """
        if self.APP_ENV is AppEnv.PRODUCTION and len(self.jwt_signing_key) < MIN_SIGNING_KEY_LENGTH:
            raise ValueError(
                "JWT_SECRET (or SECRET_KEY, when JWT_SECRET is unset) must be at least "
                f"{MIN_SIGNING_KEY_LENGTH} characters long in production."
            )
        return self

    @field_validator("API_V1_PREFIX", "MEDIA_URL_PREFIX")
    @classmethod
    def _normalise_prefix(cls, value: str) -> str:
        """Ensure a URL prefix starts with, but does not end with, ``/``."""
        prefix = value if value.startswith("/") else f"/{value}"
        return prefix.rstrip("/")

    @field_validator("FRONTEND_URL", "PUBLIC_BASE_URL")
    @classmethod
    def _normalise_frontend_url(cls, value: str) -> str:
        """Strip a trailing slash so links can be built by concatenation."""
        return value.rstrip("/")

    @model_validator(mode="after")
    def _resolve_upload_limit(self) -> Settings:
        """Fold ``MAX_UPLOAD_SIZE_MB`` into the byte limit when it is set.

        Resolved once, here, so that every reader sees one number. Leaving both
        live would let a deployment set megabytes and have the validator keep
        enforcing the default byte count.

        Returns:
            The settings, with the byte limit reconciled.
        """
        if self.MAX_UPLOAD_SIZE_MB is not None:
            object.__setattr__(self, "MAX_UPLOAD_SIZE_BYTES", self.MAX_UPLOAD_SIZE_MB * 1024 * 1024)
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ai_enabled(self) -> bool:
        """Whether an API key is configured for the AI provider."""
        return bool(self.GROQ_API_KEY and self.GROQ_API_KEY.strip())

    @computed_field  # type: ignore[prop-decorator]
    @property
    def search_enabled(self) -> bool:
        """Whether an API key is configured for the search provider."""
        return bool(self.SEARCH_API_KEY and self.SEARCH_API_KEY.strip())

    @computed_field  # type: ignore[prop-decorator]
    @property
    def search_answer_model(self) -> str:
        """Model that writes the grounded answer."""
        return self.SEARCH_ANSWER_MODEL or self.GROQ_MODEL

    @computed_field  # type: ignore[prop-decorator]
    @property
    def mailjet_configured(self) -> bool:
        """Whether both halves of the Mailjet credential are present."""
        return bool(
            self.MAILJET_API_KEY
            and self.MAILJET_API_KEY.strip()
            and self.MAILJET_SECRET_KEY
            and self.MAILJET_SECRET_KEY.strip()
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def email_provider(self) -> str:
        """Which transport carries the platform's mail.

        Derived rather than declared, so a deployment cannot name a provider it
        has no credential for. Mailjet wins when it is configured; Resend is
        the fallback, and the answer is still ``resend`` when neither is — a
        send with no credential is refused by the transport rather than here,
        and the log should say which one refused it.
        """
        return "mailjet" if self.mailjet_configured else "resend"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def email_enabled(self) -> bool:
        """Whether a message can actually leave the process."""
        return bool(
            self.EMAIL_ENABLED
            and (self.mailjet_configured or (self.RESEND_API_KEY and self.RESEND_API_KEY.strip()))
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def maps_enabled(self) -> bool:
        """Whether the OpenStreetMap endpoints are configured.

        Nominatim and Overpass need no API key, but they do require a
        contactable ``User-Agent`` — their usage policy rejects clients that
        cannot be identified.
        """
        return bool(self.NOMINATIM_BASE_URL and self.OVERPASS_API_URL and self.USER_AGENT)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def max_upload_size_mb(self) -> float:
        """Largest accepted upload, in megabytes, for error messages."""
        return round(self.MAX_UPLOAD_SIZE_BYTES / (1024 * 1024), 2)

    # ------------------------------------------------------------------
    # Derived values
    # ------------------------------------------------------------------
    @computed_field  # type: ignore[prop-decorator]
    @property
    def jwt_signing_key(self) -> str:
        """Key used to sign and verify JWTs.

        ``JWT_SECRET`` lets the token key be rotated independently of the
        application secret; when it is unset the application secret is used.
        """
        return self.JWT_SECRET or self.SECRET_KEY

    @computed_field  # type: ignore[prop-decorator]
    @property
    def access_token_ttl_seconds(self) -> int:
        """Access-token lifetime in seconds."""
        return self.ACCESS_TOKEN_EXPIRE_MINUTES * 60

    @computed_field  # type: ignore[prop-decorator]
    @property
    def refresh_token_ttl_seconds(self) -> int:
        """Refresh-token lifetime in seconds."""
        return self.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reset_token_ttl_seconds(self) -> int:
        """Password-reset-token lifetime in seconds."""
        return self.RESET_TOKEN_EXPIRE_MINUTES * 60

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_production(self) -> bool:
        """Whether the application runs with production semantics."""
        return self.APP_ENV is AppEnv.PRODUCTION

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_testing(self) -> bool:
        """Whether the application runs inside the test suite."""
        return self.APP_ENV is AppEnv.TESTING

    @computed_field  # type: ignore[prop-decorator]
    @property
    def async_database_url(self) -> str:
        """``DATABASE_URL`` rewritten for the ``asyncpg`` driver.

        Neon (and most managed Postgres providers) hand out ``libpq`` style
        URLs carrying ``sslmode``/``channel_binding`` query parameters that
        ``asyncpg`` does not understand. Those parameters are stripped here and
        translated into driver ``connect_args`` instead.
        """
        parts = urlsplit(self.DATABASE_URL)
        scheme = "postgresql+asyncpg" if parts.scheme.startswith("postgres") else parts.scheme
        query = [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() not in _UNSUPPORTED_PG_QUERY_PARAMS
        ]
        return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_requires_ssl(self) -> bool:
        """Whether the database URL asked for an encrypted connection."""
        query = dict(parse_qsl(urlsplit(self.DATABASE_URL).query))
        return query.get("sslmode", "").lower() in _SSL_REQUIRED_MODES

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_uses_pgbouncer(self) -> bool:
        """Whether the connection targets a transaction pooler.

        Poolers such as PgBouncer (used by Neon's ``-pooler`` endpoints) break
        ``asyncpg``'s prepared-statement cache, which must therefore be
        disabled.
        """
        host = (urlsplit(self.DATABASE_URL).hostname or "").lower()
        return "pooler" in host or "pgbouncer" in host

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_host(self) -> str:
        """Database hostname, safe to log (never includes credentials)."""
        return urlsplit(self.DATABASE_URL).hostname or "unknown"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def redis_host(self) -> str:
        """Redis hostname, safe to log (never includes credentials)."""
        return urlsplit(self.REDIS_URL).hostname or "unknown"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def redis_connection_url(self) -> str:
        """``REDIS_URL`` with TLS enforced for providers that require it.

        Managed providers such as Upstash only accept encrypted connections and
        drop plaintext ones immediately after the handshake. Their dashboards
        hand out both forms, so a ``redis://`` URL pointing at such a host is
        upgraded to ``rediss://`` rather than failing at runtime.
        """
        parts = urlsplit(self.REDIS_URL)
        host = (parts.hostname or "").lower()
        if parts.scheme == "redis" and host.endswith(_TLS_ONLY_REDIS_SUFFIXES):
            return urlunsplit(("rediss", parts.netloc, parts.path, parts.query, parts.fragment))
        return self.REDIS_URL

    @computed_field  # type: ignore[prop-decorator]
    @property
    def docs_enabled(self) -> bool:
        """Whether the interactive documentation is served.

        Off in production and on everywhere else, unless ``DOCS_ENABLED`` says
        otherwise. Publishing the full API surface is a decision worth making
        deliberately rather than inheriting, so the default stays closed; a
        deployment that wants Swagger — to hand a frontend team a live
        reference, say — opts in with one variable and can withdraw it just as
        cheaply. Nothing about authentication or authorisation changes either
        way: the documentation describes the API, it does not open it.
        """
        if self.DOCS_ENABLED is not None:
            return self.DOCS_ENABLED
        return not self.is_production

    @computed_field  # type: ignore[prop-decorator]
    @property
    def docs_url(self) -> str | None:
        """Swagger UI path, or ``None`` when documentation is not served."""
        return "/docs" if self.docs_enabled else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def redoc_url(self) -> str | None:
        """ReDoc path, or ``None`` when documentation is not served."""
        return "/redoc" if self.docs_enabled else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def openapi_url(self) -> str | None:
        """OpenAPI schema path, or ``None`` when documentation is not served."""
        return "/openapi.json" if self.docs_enabled else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide :class:`Settings` singleton."""
    return Settings()  # type: ignore[call-arg]


settings: Final[Settings] = get_settings()
