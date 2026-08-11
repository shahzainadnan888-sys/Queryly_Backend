"""Reusable FastAPI dependencies.

Route handlers depend on the annotated aliases exported here rather than on
concrete managers, which keeps the API layer free of infrastructure details
and trivially overridable in tests.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, Header, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import UserRole
from app.core.config import Settings, get_settings
from app.core.constants import (
    BEARER_PREFIX,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    MIN_PAGE_SIZE,
    RETRY_AFTER_HEADER,
    RateLimitSubject,
)
from app.core.database import SessionFactory, get_db_session, get_session_factory
from app.core.exceptions import (
    AuthenticationError,
    ForbiddenError,
    InactiveUserError,
    QuerylyError,
    TooManyRequestsError,
)
from app.core.observability import route_template
from app.core.rate_limit import RateLimiter, RateLimitPolicy
from app.core.redis import get_redis
from app.core.storage import FileStorage, get_storage
from app.core.tokens import TokenPayload
from app.models.user import User
from app.repositories.auth_token_repository import (
    PasswordResetRepository,
    RefreshTokenRepository,
)
from app.repositories.base import BaseRepository
from app.repositories.business_search_repository import BusinessSearchRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.email_repository import EmailLogRepository, OneTimeCodeRepository
from app.repositories.favorite_repository import FavoriteRepository
from app.repositories.location_cache_repository import LocationCacheRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.notification_repository import NotificationRepository
from app.repositories.platform_repository import (
    ActivityRepository,
    AIUsageRepository,
    GeneratedImageRepository,
    UserSettingsRepository,
)
from app.repositories.property_image_repository import PropertyImageRepository
from app.repositories.property_repository import PropertyRepository
from app.repositories.search_history_repository import SearchHistoryRepository
from app.repositories.support_repository import (
    ComplaintRepository,
    RefundRepository,
    SupportTicketRepository,
)
from app.repositories.user_repository import UserRepository
from app.repositories.visit_repository import VisitRepository
from app.schemas.pagination import PaginationParams, SortOrder
from app.services.activity_service import ActivityService, client_address
from app.services.admin_service import AdminService
from app.services.auth_service import AuthService
from app.services.business_ranking_service import BusinessRankingService
from app.services.cache_service import CacheService
from app.services.chat_service import ChatService
from app.services.conversation_service import ConversationService
from app.services.credential_service import CredentialService
from app.services.dashboard_service import DashboardService
from app.services.device_service import DeviceService
from app.services.email_service import EmailService
from app.services.enquiry_service import PropertyEnquiryService, TicketReplyService
from app.services.favorite_service import FavoriteService
from app.services.geocoding_service import GeocodingService, ReverseGeocodingService
from app.services.groq_service import GroqService, get_groq_service
from app.services.health_service import HealthService
from app.services.image_providers import ImageProviderRegistry, get_image_registry
from app.services.image_service import ImageService
from app.services.knowledge_service import CompanyService, FaqService
from app.services.location_cache_service import LocationCacheService
from app.services.location_service import LocationService
from app.services.message_service import MessageService
from app.services.metrics_service import MetricsService, get_metrics_service
from app.services.nearby_business_service import NearbyBusinessService
from app.services.nominatim_service import NominatimService, get_nominatim_service
from app.services.notification_service import NotificationService
from app.services.overpass_service import OverpassService, get_overpass_service
from app.services.place_intent_service import PlaceIntentService
from app.services.prompts import SystemPromptBuilder, get_prompt_builder
from app.services.property_image_service import PropertyImageService
from app.services.property_service import PropertyService
from app.services.recommendation_service import RecommendationService
from app.services.reengagement_service import ReengagementService
from app.services.request_queue_service import RequestQueueService
from app.services.revision_service import RevisionService
from app.services.search_cache_service import SearchCacheService
from app.services.search_decision_service import SearchDecisionService
from app.services.search_ranking_service import SearchRankingService
from app.services.search_service import SearchService
from app.services.settings_service import SettingsService
from app.services.support_orchestrator import CustomerSupportOrchestrator
from app.services.support_service import (
    ComplaintService,
    RefundService,
    SupportTicketService,
)
from app.services.tavily_service import TavilyService, get_tavily_service
from app.services.token_service import TokenService
from app.services.upload_service import UploadService
from app.services.usage_service import UsageService
from app.services.user_service import UserService
from app.services.verification_service import VerificationService
from app.services.visit_service import VisitService

# ----------------------------------------------------------------------
# Infrastructure
# ----------------------------------------------------------------------
SettingsDep = Annotated[Settings, Depends(get_settings)]
"""Application settings singleton."""

DBSessionDep = Annotated[AsyncSession, Depends(get_db_session)]
"""Transactional database session, committed when the request succeeds."""

RedisDep = Annotated[Redis, Depends(get_redis)]
"""Shared, pooled Redis client."""

SessionFactoryDep = Annotated[SessionFactory, Depends(get_session_factory)]
"""Factory opening a session that outlives the request scope, for streaming."""


# ----------------------------------------------------------------------
# Request scope
# ----------------------------------------------------------------------
def get_request_id_dep(request: Request) -> str:
    """Return the correlation id assigned to the current request."""
    return getattr(request.state, "request_id", "-")


RequestIDDep = Annotated[str, Depends(get_request_id_dep)]
"""Correlation id of the current request."""


def get_user_agent(user_agent: Annotated[str | None, Header()] = None) -> str:
    """Return the caller's ``User-Agent`` header, or ``"unknown"``."""
    return user_agent or "unknown"


UserAgentDep = Annotated[str, Depends(get_user_agent)]
"""Caller-provided ``User-Agent`` header."""


def get_client_ip(request: Request, config: SettingsDep) -> str | None:
    """Return the address the request came from."""
    return client_address(request, trust_proxy=config.RATE_LIMIT_TRUST_PROXY_HEADERS)


ClientIPDep = Annotated[str | None, Depends(get_client_ip)]
"""Address the request came from, honouring proxy headers only when trusted."""


# ----------------------------------------------------------------------
# Pagination
# ----------------------------------------------------------------------
def get_pagination_params(
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    page_size: Annotated[
        int,
        Query(
            ge=MIN_PAGE_SIZE,
            le=MAX_PAGE_SIZE,
            description="Number of items per page.",
        ),
    ] = DEFAULT_PAGE_SIZE,
    sort_by: Annotated[str | None, Query(description="Field name to sort by.")] = None,
    sort_order: Annotated[SortOrder, Query(description="Sort direction.")] = SortOrder.ASC,
) -> PaginationParams:
    """Collect and validate pagination query parameters.

    Args:
        page: 1-based page number.
        page_size: Number of items per page.
        sort_by: Optional field name to sort by.
        sort_order: Sort direction.

    Returns:
        The validated :class:`~app.schemas.pagination.PaginationParams`.
    """
    return PaginationParams(page=page, page_size=page_size, sort_by=sort_by, sort_order=sort_order)


PaginationDep = Annotated[PaginationParams, Depends(get_pagination_params)]
"""Validated pagination parameters."""


# ----------------------------------------------------------------------
# Services
# ----------------------------------------------------------------------
def get_metrics_recorder() -> MetricsService:
    """Return the shared metrics registry."""
    return get_metrics_service()


MetricsServiceDep = Annotated[MetricsService, Depends(get_metrics_recorder)]
"""Runtime metrics registry for this worker."""


def get_cache_service(
    cache: RedisDep, config: SettingsDep, recorder: MetricsServiceDep
) -> CacheService:
    """Build the application cache for the current request."""
    return CacheService(cache=cache, config=config, recorder=recorder)


CacheServiceDep = Annotated[CacheService, Depends(get_cache_service)]
"""Reusable application cache."""


def get_request_queue_service(
    cache: RedisDep, config: SettingsDep, recorder: MetricsServiceDep
) -> RequestQueueService:
    """Build the request de-duplication service for the current request."""
    return RequestQueueService(cache=cache, config=config, recorder=recorder)


RequestQueueServiceDep = Annotated[RequestQueueService, Depends(get_request_queue_service)]
"""Rejects duplicate submissions and coalesces identical work."""


def get_limiter(cache: RedisDep, config: SettingsDep, recorder: MetricsServiceDep) -> RateLimiter:
    """Build a rate limiter bound to the request's Redis client."""
    return RateLimiter(cache=cache, config=config, recorder=recorder)


RateLimiterDep = Annotated[RateLimiter, Depends(get_limiter)]
"""Redis-backed rate limiter."""


def get_health_service(config: SettingsDep) -> HealthService:
    """Build the health service.

    The service probes the managers directly, so it deliberately does not take
    a request-scoped session: health checks must work even while the pool is
    saturated.
    """
    return HealthService(config=config)


HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]
"""Health reporting service."""


# ----------------------------------------------------------------------
# Repositories
# ----------------------------------------------------------------------
def repository_provider[RepositoryT: BaseRepository[Any]](
    repository_type: type[RepositoryT],
) -> Callable[[AsyncSession], RepositoryT]:
    """Return a dependency callable that builds ``repository_type``.

    Repositories are cheap objects bound to the request-scoped session, so one
    is constructed per request rather than shared.

    Args:
        repository_type: Repository class to instantiate.

    Returns:
        A FastAPI-compatible provider for that repository.
    """

    def provider(session: DBSessionDep) -> RepositoryT:
        """Build the repository for the current request."""
        return repository_type(session)

    provider.__name__ = f"get_{repository_type.__name__.lower()}"
    provider.__doc__ = f"Provide a request-scoped :class:`{repository_type.__name__}`."
    return provider


get_user_repository = repository_provider(UserRepository)
get_conversation_repository = repository_provider(ConversationRepository)
get_message_repository = repository_provider(MessageRepository)
get_search_history_repository = repository_provider(SearchHistoryRepository)
get_favorite_repository = repository_provider(FavoriteRepository)
get_business_search_repository = repository_provider(BusinessSearchRepository)
get_location_cache_repository = repository_provider(LocationCacheRepository)

UserRepositoryDep = Annotated[UserRepository, Depends(get_user_repository)]
"""Request-scoped user repository."""

ConversationRepositoryDep = Annotated[ConversationRepository, Depends(get_conversation_repository)]
"""Request-scoped conversation repository."""

MessageRepositoryDep = Annotated[MessageRepository, Depends(get_message_repository)]
"""Request-scoped message repository."""

SearchHistoryRepositoryDep = Annotated[
    SearchHistoryRepository, Depends(get_search_history_repository)
]
"""Request-scoped search-history repository."""

FavoriteRepositoryDep = Annotated[FavoriteRepository, Depends(get_favorite_repository)]
"""Request-scoped favourites repository."""

BusinessSearchRepositoryDep = Annotated[
    BusinessSearchRepository, Depends(get_business_search_repository)
]
"""Request-scoped business-search cache repository."""

LocationCacheRepositoryDep = Annotated[
    LocationCacheRepository, Depends(get_location_cache_repository)
]
"""Request-scoped geocoding cache repository."""

get_property_repository = repository_provider(PropertyRepository)
get_property_image_repository = repository_provider(PropertyImageRepository)
get_visit_repository = repository_provider(VisitRepository)
get_ticket_repository = repository_provider(SupportTicketRepository)
get_complaint_repository = repository_provider(ComplaintRepository)
get_refund_repository = repository_provider(RefundRepository)
get_notification_repository = repository_provider(NotificationRepository)
get_activity_repository = repository_provider(ActivityRepository)
get_generated_image_repository = repository_provider(GeneratedImageRepository)
get_user_settings_repository = repository_provider(UserSettingsRepository)
get_ai_usage_repository = repository_provider(AIUsageRepository)
get_email_log_repository = repository_provider(EmailLogRepository)
get_one_time_code_repository = repository_provider(OneTimeCodeRepository)
get_refresh_token_repository = repository_provider(RefreshTokenRepository)
get_password_reset_repository = repository_provider(PasswordResetRepository)

PropertyRepositoryDep = Annotated[PropertyRepository, Depends(get_property_repository)]
"""Request-scoped property repository."""

PropertyImageRepositoryDep = Annotated[
    PropertyImageRepository, Depends(get_property_image_repository)
]
"""Request-scoped property-photograph repository."""

VisitRepositoryDep = Annotated[VisitRepository, Depends(get_visit_repository)]
"""Request-scoped viewing repository."""

TicketRepositoryDep = Annotated[SupportTicketRepository, Depends(get_ticket_repository)]
"""Request-scoped support-ticket repository."""

ComplaintRepositoryDep = Annotated[ComplaintRepository, Depends(get_complaint_repository)]
"""Request-scoped complaint repository."""

RefundRepositoryDep = Annotated[RefundRepository, Depends(get_refund_repository)]
"""Request-scoped refund repository."""

NotificationRepositoryDep = Annotated[NotificationRepository, Depends(get_notification_repository)]
"""Request-scoped notification repository."""

ActivityRepositoryDep = Annotated[ActivityRepository, Depends(get_activity_repository)]
"""Request-scoped activity repository."""

GeneratedImageRepositoryDep = Annotated[
    GeneratedImageRepository, Depends(get_generated_image_repository)
]
"""Request-scoped generated-image repository."""

UserSettingsRepositoryDep = Annotated[UserSettingsRepository, Depends(get_user_settings_repository)]
"""Request-scoped user-settings repository."""

AIUsageRepositoryDep = Annotated[AIUsageRepository, Depends(get_ai_usage_repository)]
"""Request-scoped AI usage repository."""

EmailLogRepositoryDep = Annotated[EmailLogRepository, Depends(get_email_log_repository)]
"""Request-scoped email delivery log repository."""

OneTimeCodeRepositoryDep = Annotated[OneTimeCodeRepository, Depends(get_one_time_code_repository)]
"""Request-scoped one-time code repository."""

RefreshTokenRepositoryDep = Annotated[RefreshTokenRepository, Depends(get_refresh_token_repository)]
"""Request-scoped refresh-token repository."""

PasswordResetRepositoryDep = Annotated[
    PasswordResetRepository, Depends(get_password_reset_repository)
]
"""Request-scoped password-reset repository."""


# ----------------------------------------------------------------------
# Authentication
# ----------------------------------------------------------------------
bearer_scheme = HTTPBearer(
    scheme_name="Bearer",
    description="Access token issued by `/api/v1/auth/login`.",
    auto_error=False,
)
"""Extracts ``Authorization: Bearer <token>``.

``auto_error`` is off so a missing header raises the application's own
:class:`~app.core.exceptions.AuthenticationError`, keeping the response in the
standard envelope instead of FastAPI's default shape.
"""

BearerCredentialsDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]
"""Raw bearer credentials, or ``None`` when the header is absent."""


def get_token_service(cache: RedisDep, config: SettingsDep) -> TokenService:
    """Build the token service for the current request."""
    return TokenService(cache=cache, config=config)


TokenServiceDep = Annotated[TokenService, Depends(get_token_service)]
"""Token issuance and revocation service."""


def get_credential_service(
    refresh_tokens: RefreshTokenRepositoryDep,
    password_resets: PasswordResetRepositoryDep,
    config: SettingsDep,
) -> CredentialService:
    """Build the durable credential service for the current request."""
    return CredentialService(
        refresh_tokens=refresh_tokens,
        password_resets=password_resets,
        config=config,
    )


CredentialServiceDep = Annotated[CredentialService, Depends(get_credential_service)]
"""Durable record of every long-lived credential issued to an account."""


def get_auth_service(
    users: UserRepositoryDep,
    tokens: TokenServiceDep,
    credentials: CredentialServiceDep,
    config: SettingsDep,
) -> AuthService:
    """Build the authentication service for the current request."""
    return AuthService(users=users, tokens=tokens, credentials=credentials, config=config)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
"""Authentication and credential-management service."""


def get_settings_service(
    users: UserRepositoryDep, settings_repo: UserSettingsRepositoryDep, config: SettingsDep
) -> SettingsService:
    """Build the preferences service for the current request."""
    return SettingsService(users=users, settings_repo=settings_repo, config=config)


SettingsServiceDep = Annotated[SettingsService, Depends(get_settings_service)]
"""Per-account preferences, onboarding state and the public app config."""


def get_file_storage(config: SettingsDep) -> FileStorage:
    """Return the configured file-storage backend."""
    return get_storage(config)


FileStorageDep = Annotated[FileStorage, Depends(get_file_storage)]
"""Backend holding uploaded files."""


def get_user_service(
    users: UserRepositoryDep,
    storage: FileStorageDep,
    cache: CacheServiceDep,
    config: SettingsDep,
) -> UserService:
    """Build the user-management service for the current request."""
    return UserService(users=users, storage=storage, cache=cache, config=config)


UserServiceDep = Annotated[UserService, Depends(get_user_service)]
"""Profile and account-management service."""


# ----------------------------------------------------------------------
# AI chat
# ----------------------------------------------------------------------
def get_ai_client() -> GroqService:
    """Return the shared AI provider client."""
    return get_groq_service()


GroqServiceDep = Annotated[GroqService, Depends(get_ai_client)]
"""Groq chat-completion client."""


def get_system_prompt_builder(config: SettingsDep) -> SystemPromptBuilder:
    """Return the builder that assembles the system prompt."""
    return get_prompt_builder(config)


PromptBuilderDep = Annotated[SystemPromptBuilder, Depends(get_system_prompt_builder)]
"""System-prompt builder."""


def get_conversation_service(
    conversations: ConversationRepositoryDep, cache: CacheServiceDep, config: SettingsDep
) -> ConversationService:
    """Build the conversation service for the current request."""
    return ConversationService(conversations=conversations, cache=cache, config=config)


ConversationServiceDep = Annotated[ConversationService, Depends(get_conversation_service)]
"""Conversation lifecycle service."""


def get_message_service(messages: MessageRepositoryDep, config: SettingsDep) -> MessageService:
    """Build the message service for the current request."""
    return MessageService(messages=messages, config=config)


MessageServiceDep = Annotated[MessageService, Depends(get_message_service)]
"""Message persistence service."""


def get_usage_service(usage: AIUsageRepositoryDep, config: SettingsDep) -> UsageService:
    """Build the model-usage ledger for the current request."""
    return UsageService(usage, config=config)


UsageServiceDep = Annotated[UsageService, Depends(get_usage_service)]
"""Records and reports what the AI provider was asked to do."""


def get_revision_service(
    messages: MessageRepositoryDep,
    conversations: ConversationServiceDep,
    config: SettingsDep,
) -> RevisionService:
    """Build the edit/regeneration service for the current request."""
    return RevisionService(messages=messages, conversations=conversations, config=config)


RevisionServiceDep = Annotated[RevisionService, Depends(get_revision_service)]
"""Prepares a thread for a re-run and records what was replaced."""


def get_chat_service(
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
    groq: GroqServiceDep,
    prompts: PromptBuilderDep,
    usage: UsageServiceDep,
    revisions: RevisionServiceDep,
    config: SettingsDep,
) -> ChatService:
    """Build the chat orchestration service for the current request."""
    return ChatService(
        conversations=conversations,
        messages=messages,
        groq=groq,
        prompts=prompts,
        usage=usage,
        revisions=revisions,
        config=config,
    )


ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]
"""Chat orchestration service."""


# ----------------------------------------------------------------------
# Web search
# ----------------------------------------------------------------------
def get_favorite_service(
    favorites: FavoriteRepositoryDep, cache: CacheServiceDep, config: SettingsDep
) -> FavoriteService:
    """Build the favourites service for the current request."""
    return FavoriteService(favorites=favorites, cache=cache, config=config)


FavoriteServiceDep = Annotated[FavoriteService, Depends(get_favorite_service)]
"""Bookmark management service."""


def get_dashboard_service(
    conversations: ConversationRepositoryDep,
    messages: MessageRepositoryDep,
    history: SearchHistoryRepositoryDep,
    favorites: FavoriteRepositoryDep,
    cache: CacheServiceDep,
    config: SettingsDep,
) -> DashboardService:
    """Build the dashboard service for the current request."""
    return DashboardService(
        conversations=conversations,
        messages=messages,
        history=history,
        favorites=favorites,
        cache=cache,
        config=config,
    )


DashboardServiceDep = Annotated[DashboardService, Depends(get_dashboard_service)]
"""Per-user activity summary service."""


def get_admin_service(
    users: UserRepositoryDep,
    conversations: ConversationRepositoryDep,
    messages: MessageRepositoryDep,
    history: SearchHistoryRepositoryDep,
    favorites: FavoriteRepositoryDep,
    cache: CacheServiceDep,
    recorder: MetricsServiceDep,
    config: SettingsDep,
) -> AdminService:
    """Build the administration service for the current request."""
    return AdminService(
        users=users,
        conversations=conversations,
        messages=messages,
        history=history,
        favorites=favorites,
        cache=cache,
        recorder=recorder,
        config=config,
    )


AdminServiceDep = Annotated[AdminService, Depends(get_admin_service)]
"""Account moderation and platform reporting service."""


def get_search_provider() -> TavilyService:
    """Return the shared search provider client."""
    return get_tavily_service()


TavilyServiceDep = Annotated[TavilyService, Depends(get_search_provider)]
"""Tavily web-search client."""


def get_search_decision_service(groq: GroqServiceDep, config: SettingsDep) -> SearchDecisionService:
    """Build the search decision engine for the current request."""
    return SearchDecisionService(groq=groq, config=config)


SearchDecisionServiceDep = Annotated[SearchDecisionService, Depends(get_search_decision_service)]
"""Decides whether a message needs the live web."""


def get_search_ranking_service(config: SettingsDep) -> SearchRankingService:
    """Build the result-ranking service for the current request."""
    return SearchRankingService(config=config)


SearchRankingServiceDep = Annotated[SearchRankingService, Depends(get_search_ranking_service)]
"""Scores, orders and de-duplicates search results."""


def get_search_cache_service(cache: RedisDep, config: SettingsDep) -> SearchCacheService:
    """Build the search cache for the current request."""
    return SearchCacheService(cache=cache, config=config)


SearchCacheServiceDep = Annotated[SearchCacheService, Depends(get_search_cache_service)]
"""Caches search results and collapses duplicate requests."""


# ----------------------------------------------------------------------
# Maps and places
# ----------------------------------------------------------------------
def get_geocoder() -> NominatimService:
    """Return the shared geocoder client."""
    return get_nominatim_service()


NominatimServiceDep = Annotated[NominatimService, Depends(get_geocoder)]
"""Nominatim geocoding client."""


def get_place_provider() -> OverpassService:
    """Return the shared place-provider client."""
    return get_overpass_service()


OverpassServiceDep = Annotated[OverpassService, Depends(get_place_provider)]
"""Overpass place-search client."""


def get_location_cache_service(cache: RedisDep, config: SettingsDep) -> LocationCacheService:
    """Build the location cache for the current request."""
    return LocationCacheService(cache=cache, config=config)


LocationCacheServiceDep = Annotated[LocationCacheService, Depends(get_location_cache_service)]
"""Caches geocoding and nearby-search results."""


def get_business_ranking_service(config: SettingsDep) -> BusinessRankingService:
    """Build the place-ranking service for the current request."""
    return BusinessRankingService(config=config)


BusinessRankingServiceDep = Annotated[BusinessRankingService, Depends(get_business_ranking_service)]
"""Scores and orders nearby places."""


def get_geocoding_service(
    provider: NominatimServiceDep,
    cache: LocationCacheServiceDep,
    store: LocationCacheRepositoryDep,
    config: SettingsDep,
) -> GeocodingService:
    """Build the forward-geocoding service for the current request."""
    return GeocodingService(provider=provider, location_cache=cache, store=store, config=config)


GeocodingServiceDep = Annotated[GeocodingService, Depends(get_geocoding_service)]
"""Resolves addresses into coordinates."""


def get_reverse_geocoding_service(
    provider: NominatimServiceDep,
    cache: LocationCacheServiceDep,
    store: LocationCacheRepositoryDep,
    config: SettingsDep,
) -> ReverseGeocodingService:
    """Build the reverse-geocoding service for the current request."""
    return ReverseGeocodingService(
        provider=provider, location_cache=cache, store=store, config=config
    )


ReverseGeocodingServiceDep = Annotated[
    ReverseGeocodingService, Depends(get_reverse_geocoding_service)
]
"""Resolves coordinates into addresses."""


def get_nearby_business_service(
    provider: OverpassServiceDep,
    ranking: BusinessRankingServiceDep,
    cache: LocationCacheServiceDep,
    geocoding: GeocodingServiceDep,
    reverse: ReverseGeocodingServiceDep,
    store: BusinessSearchRepositoryDep,
    config: SettingsDep,
) -> NearbyBusinessService:
    """Build the nearby-place service for the current request."""
    return NearbyBusinessService(
        provider=provider,
        ranking=ranking,
        location_cache=cache,
        geocoding=geocoding,
        reverse=reverse,
        store=store,
        config=config,
    )


NearbyBusinessServiceDep = Annotated[NearbyBusinessService, Depends(get_nearby_business_service)]
"""Finds and ranks places around a point."""


def get_place_intent_service(groq: GroqServiceDep, config: SettingsDep) -> PlaceIntentService:
    """Build the place-intent classifier for the current request."""
    return PlaceIntentService(groq=groq, config=config)


PlaceIntentServiceDep = Annotated[PlaceIntentService, Depends(get_place_intent_service)]
"""Decides whether a message wants a nearby place."""


def get_location_service(
    geocoding: GeocodingServiceDep,
    reverse: ReverseGeocodingServiceDep,
    nearby: NearbyBusinessServiceDep,
    users: UserRepositoryDep,
    history: SearchHistoryRepositoryDep,
    config: SettingsDep,
) -> LocationService:
    """Build the location service for the current request."""
    return LocationService(
        geocoding=geocoding,
        reverse=reverse,
        nearby=nearby,
        users=users,
        history=history,
        config=config,
    )


LocationServiceDep = Annotated[LocationService, Depends(get_location_service)]
"""Geocoding, nearby search and location history."""


def build_search_service(
    session: AsyncSession,
    *,
    groq: GroqService,
    prompts: SystemPromptBuilder,
    provider: TavilyService,
    cache: Redis,
    geocoder: NominatimService,
    place_provider: OverpassService,
    config: Settings,
) -> SearchService:
    """Assemble the whole search pipeline around one session.

    The streaming endpoint cannot use request-scoped dependencies — FastAPI
    closes them before the body is sent — so it opens a session of its own and
    calls this. Both paths therefore wire the pipeline exactly once, which is
    what keeps a streamed turn from quietly losing a stage.

    Args:
        session: Session the repositories bind to.
        groq: The AI provider client.
        prompts: Builder assembling the system prompt.
        provider: The web-search provider client.
        cache: Redis client backing every cache in the pipeline.
        geocoder: Geocoding client.
        place_provider: Nearby-place provider client.
        config: Settings instance.

    Returns:
        A fully wired search service.
    """
    application_cache = CacheService(cache=cache, config=config)
    location_cache = LocationCacheService(cache=cache, config=config)
    location_store = LocationCacheRepository(session)
    geocoding = GeocodingService(
        provider=geocoder, location_cache=location_cache, store=location_store, config=config
    )
    reverse = ReverseGeocodingService(
        provider=geocoder, location_cache=location_cache, store=location_store, config=config
    )
    history = SearchHistoryRepository(session)
    location = LocationService(
        geocoding=geocoding,
        reverse=reverse,
        nearby=NearbyBusinessService(
            provider=place_provider,
            ranking=BusinessRankingService(config=config),
            location_cache=location_cache,
            geocoding=geocoding,
            reverse=reverse,
            store=BusinessSearchRepository(session),
            config=config,
        ),
        users=UserRepository(session),
        history=history,
        config=config,
    )
    chat = ChatService(
        conversations=ConversationService(
            conversations=ConversationRepository(session), cache=application_cache, config=config
        ),
        messages=MessageService(messages=MessageRepository(session), config=config),
        groq=groq,
        prompts=prompts,
        config=config,
    )
    return SearchService(
        chat=chat,
        decisions=SearchDecisionService(groq=groq, config=config),
        provider=provider,
        ranking=SearchRankingService(config=config),
        search_cache=SearchCacheService(cache=cache, config=config),
        history=history,
        places=PlaceIntentService(groq=groq, config=config),
        location=location,
        config=config,
    )


def get_search_service(
    session: DBSessionDep,
    groq: GroqServiceDep,
    prompts: PromptBuilderDep,
    provider: TavilyServiceDep,
    cache: RedisDep,
    geocoder: NominatimServiceDep,
    place_provider: OverpassServiceDep,
    config: SettingsDep,
) -> SearchService:
    """Build the web-search pipeline for the current request."""
    return build_search_service(
        session,
        groq=groq,
        prompts=prompts,
        provider=provider,
        cache=cache,
        geocoder=geocoder,
        place_provider=place_provider,
        config=config,
    )


SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]
"""The web-search pipeline."""


# ----------------------------------------------------------------------
# Real estate and customer support
# ----------------------------------------------------------------------
def get_property_service(properties: PropertyRepositoryDep, config: SettingsDep) -> PropertyService:
    """Build the catalogue service for the current request."""
    return PropertyService(properties, config=config)


PropertyServiceDep = Annotated[PropertyService, Depends(get_property_service)]
"""Reads over the property catalogue."""


def get_recommendation_service(
    properties: PropertyRepositoryDep, config: SettingsDep
) -> RecommendationService:
    """Build the recommendation ranker for the current request."""
    return RecommendationService(properties, config=config)


RecommendationServiceDep = Annotated[RecommendationService, Depends(get_recommendation_service)]
"""Ranks listings against a customer's stated preferences."""


def get_visit_service(
    visits: VisitRepositoryDep, properties: PropertyRepositoryDep, config: SettingsDep
) -> VisitService:
    """Build the viewing service for the current request."""
    return VisitService(visits, properties, config=config)


VisitServiceDep = Annotated[VisitService, Depends(get_visit_service)]
"""Books, moves and cancels property viewings."""


def get_ticket_service(tickets: TicketRepositoryDep, config: SettingsDep) -> SupportTicketService:
    """Build the support-ticket service for the current request."""
    return SupportTicketService(tickets, config=config)


TicketServiceDep = Annotated[SupportTicketService, Depends(get_ticket_service)]
"""Raises, reads and escalates support tickets."""


def get_complaint_service(
    complaints: ComplaintRepositoryDep, tickets: TicketServiceDep, config: SettingsDep
) -> ComplaintService:
    """Build the complaint service for the current request."""
    return ComplaintService(complaints, tickets, config=config)


ComplaintServiceDep = Annotated[ComplaintService, Depends(get_complaint_service)]
"""Records complaints against the service."""


def get_refund_service(
    refunds: RefundRepositoryDep, tickets: TicketServiceDep, config: SettingsDep
) -> RefundService:
    """Build the refund service for the current request."""
    return RefundService(refunds, tickets, config=config)


RefundServiceDep = Annotated[RefundService, Depends(get_refund_service)]
"""Opens and decides refund requests."""


def get_faq_service(config: SettingsDep) -> FaqService:
    """Build the answered-questions service."""
    return FaqService(config=config)


FaqServiceDep = Annotated[FaqService, Depends(get_faq_service)]
"""Reads over the answered-questions library."""


def get_company_service(config: SettingsDep) -> CompanyService:
    """Build the company-profile service."""
    return CompanyService(config=config)


CompanyServiceDep = Annotated[CompanyService, Depends(get_company_service)]
"""Reads over the company profile."""


def get_support_orchestrator(
    faqs: FaqServiceDep,
    company: CompanyServiceDep,
    recommendations: RecommendationServiceDep,
    tickets: TicketRepositoryDep,
    groq: GroqServiceDep,
    config: SettingsDep,
) -> CustomerSupportOrchestrator:
    """Build the support orchestrator for the current request."""
    return CustomerSupportOrchestrator(
        faqs=faqs,
        company=company,
        recommendations=recommendations,
        tickets=tickets,
        groq=groq,
        config=config,
    )


SupportOrchestratorDep = Annotated[CustomerSupportOrchestrator, Depends(get_support_orchestrator)]
"""Classifies a support message and gathers the context its intent needs."""


# ----------------------------------------------------------------------
# Notifications, activity, uploads and images
# ----------------------------------------------------------------------
def get_notification_service(
    notifications: NotificationRepositoryDep, cache: RedisDep, config: SettingsDep
) -> NotificationService:
    """Build the notification service for the current request."""
    return NotificationService(notifications, cache=cache, config=config)


NotificationServiceDep = Annotated[NotificationService, Depends(get_notification_service)]
"""Writes and reads a user's notification feed."""


def get_activity_service(activities: ActivityRepositoryDep, config: SettingsDep) -> ActivityService:
    """Build the activity timeline service for the current request."""
    return ActivityService(activities, config=config)


ActivityServiceDep = Annotated[ActivityService, Depends(get_activity_service)]
"""Records and reads what an account has done."""


def get_upload_service(storage: FileStorageDep, config: SettingsDep) -> UploadService:
    """Build the upload service for the current request."""
    return UploadService(storage, config=config)


UploadServiceDep = Annotated[UploadService, Depends(get_upload_service)]
"""Validates uploads by their bytes and writes them to storage."""


# Defined here rather than beside the other real-estate providers because it
# depends on the upload service, which is built above.
def get_property_image_service(
    images: PropertyImageRepositoryDep,
    properties: PropertyRepositoryDep,
    uploads: UploadServiceDep,
    config: SettingsDep,
) -> PropertyImageService:
    """Build the property-photograph service for the current request."""
    return PropertyImageService(images, properties, uploads, config=config)


PropertyImageServiceDep = Annotated[PropertyImageService, Depends(get_property_image_service)]
"""Uploads, orders and removes the photographs of a listing."""


def get_image_provider_registry(config: SettingsDep) -> ImageProviderRegistry:
    """Return the shared image-provider registry."""
    return get_image_registry(config)


ImageRegistryDep = Annotated[ImageProviderRegistry, Depends(get_image_provider_registry)]
"""Resolves the configured image-generation provider."""


def get_image_service(
    images: GeneratedImageRepositoryDep,
    registry: ImageRegistryDep,
    uploads: UploadServiceDep,
    config: SettingsDep,
) -> ImageService:
    """Build the image-generation service for the current request."""
    return ImageService(images, registry=registry, uploads=uploads, config=config)


ImageServiceDep = Annotated[ImageService, Depends(get_image_service)]
"""Runs image-generation jobs and reads their history."""


# ----------------------------------------------------------------------
# Email
# ----------------------------------------------------------------------
def get_email_service(logs: EmailLogRepositoryDep, config: SettingsDep) -> EmailService:
    """Build the email service for the current request."""
    return EmailService(logs, config=config)


EmailServiceDep = Annotated[EmailService, Depends(get_email_service)]
"""Sends every message the platform sends, and records each attempt."""


def get_verification_service(
    codes: OneTimeCodeRepositoryDep,
    users: UserRepositoryDep,
    cache: RedisDep,
    config: SettingsDep,
) -> VerificationService:
    """Build the one-time-code service for the current request."""
    return VerificationService(codes=codes, users=users, cache=cache, config=config)


VerificationServiceDep = Annotated[VerificationService, Depends(get_verification_service)]
"""Issues and verifies the codes that confirm an email address."""


def get_device_service(cache: RedisDep, config: SettingsDep) -> DeviceService:
    """Build the device-recognition service for the current request."""
    return DeviceService(cache=cache, config=config)


DeviceServiceDep = Annotated[DeviceService, Depends(get_device_service)]
"""Remembers which devices an account has signed in from."""


def get_ticket_reply_service(
    tickets: TicketRepositoryDep, config: SettingsDep
) -> TicketReplyService:
    """Build the ticket-reply service for the current request."""
    return TicketReplyService(tickets=tickets, config=config)


TicketReplyServiceDep = Annotated[TicketReplyService, Depends(get_ticket_reply_service)]
"""Adds and reads the messages on a support ticket."""


def get_enquiry_service(
    properties: PropertyRepositoryDep, config: SettingsDep
) -> PropertyEnquiryService:
    """Build the property-enquiry service for the current request."""
    return PropertyEnquiryService(properties=properties, config=config)


EnquiryServiceDep = Annotated[PropertyEnquiryService, Depends(get_enquiry_service)]
"""Passes a question about a listing to whoever is selling it."""


def get_reengagement_service(
    emails: EmailServiceDep,
    logs: EmailLogRepositoryDep,
    properties: PropertyRepositoryDep,
    config: SettingsDep,
) -> ReengagementService:
    """Build the re-engagement campaign runner for the current request."""
    return ReengagementService(emails=emails, logs=logs, properties=properties, config=config)


ReengagementServiceDep = Annotated[ReengagementService, Depends(get_reengagement_service)]
"""Runs the weekly digest and the two idle nudges."""


async def get_access_token_payload(
    credentials: BearerCredentialsDep, tokens: TokenServiceDep
) -> TokenPayload:
    """Validate the bearer token carried by the request.

    Args:
        credentials: Parsed ``Authorization`` header, if present.
        tokens: Service used to verify the token and its revocation state.

    Returns:
        The validated access-token payload.

    Raises:
        AuthenticationError: If the header is missing, uses another scheme, or
            carries a token that is invalid, expired or revoked.
    """
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Authentication credentials were not supplied.")
    if credentials.scheme.lower() != BEARER_PREFIX.lower():
        raise AuthenticationError("The Authorization header must use the Bearer scheme.")

    return await tokens.verify_access_token(credentials.credentials)


TokenPayloadDep = Annotated[TokenPayload, Depends(get_access_token_payload)]
"""Validated claims of the caller's access token."""


async def get_current_user(payload: TokenPayloadDep, users: UserRepositoryDep) -> User:
    """Resolve the account the access token was issued for.

    Args:
        payload: Validated access-token claims.
        users: Repository used to load the account.

    Returns:
        The authenticated account, which may be inactive.

    Raises:
        AuthenticationError: If the account no longer exists — the token is
            valid but names nobody, so it is treated as a bad credential rather
            than a missing resource.
    """
    user = await users.get(payload.user_id)
    if user is None:
        raise AuthenticationError("The account this token belongs to no longer exists.")
    return user


CurrentUserDep = Annotated[User, Depends(get_current_user)]
"""The authenticated account, active or not."""


async def get_current_active_user(user: CurrentUserDep) -> User:
    """Require that the authenticated account is active.

    Args:
        user: The authenticated account.

    Returns:
        The account.

    Raises:
        InactiveUserError: If the account has been deactivated.
    """
    if not user.is_active:
        raise InactiveUserError()
    return user


ActiveUserDep = Annotated[User, Depends(get_current_active_user)]
"""The authenticated account, guaranteed to be active."""


async def get_current_superuser(user: ActiveUserDep) -> User:
    """Require that the authenticated account holds platform privileges.

    Args:
        user: The authenticated, active account.

    Returns:
        The account.

    Raises:
        ForbiddenError: If the account is not a superuser.
    """
    if not user.is_superuser:
        raise ForbiddenError("This action requires elevated privileges.")
    return user


SuperuserDep = Annotated[User, Depends(get_current_superuser)]
"""The authenticated account, guaranteed to be an active superuser."""


def require_roles(*roles: UserRole) -> Callable[[User], Awaitable[User]]:
    """Return a dependency admitting only the named roles.

    Built as a factory rather than one dependency per role so a new role, or a
    route that admits two, costs a call rather than a new function. An
    administrator is admitted everywhere without being listed: a permission
    system where the top role has to be repeated on every route eventually
    misses one.

    Args:
        *roles: Roles allowed through.

    Returns:
        A dependency yielding the account when its role is admitted.

    Raises:
        ValueError: If called with no roles, which would admit nobody and is
            certainly a mistake at the call site.
    """
    if not roles:
        raise ValueError("require_roles needs at least one role.")

    admitted = frozenset(roles) | {UserRole.ADMIN}

    async def dependency(user: ActiveUserDep) -> User:
        """Admit the account when it holds one of the required roles."""
        if user.role not in admitted:
            wanted = ", ".join(sorted(role.value for role in roles))
            raise ForbiddenError(f"This action requires one of these roles: {wanted}.")
        return user

    dependency.__name__ = f"require_{'_or_'.join(sorted(role.value for role in roles))}"
    return dependency


StaffDep = Annotated[User, Depends(require_roles(UserRole.SUPPORT_AGENT))]
"""The authenticated account, guaranteed to be a support agent or administrator."""


async def get_optional_current_user(
    credentials: BearerCredentialsDep, tokens: TokenServiceDep, users: UserRepositoryDep
) -> User | None:
    """Resolve the caller when they are signed in, without requiring it.

    Endpoints that personalise a public response use this: a missing or unusable
    credential yields ``None`` instead of a 401.

    Args:
        credentials: Parsed ``Authorization`` header, if present.
        tokens: Service used to verify the token.
        users: Repository used to load the account.

    Returns:
        The active account, or ``None`` when the caller is anonymous.
    """
    if credentials is None or not credentials.credentials:
        return None
    try:
        payload = await tokens.verify_access_token(credentials.credentials)
    except QuerylyError:
        return None

    user = await users.get(payload.user_id)
    return user if user is not None and user.is_active else None


OptionalUserDep = Annotated[User | None, Depends(get_optional_current_user)]
"""The authenticated account when one is present, otherwise ``None``."""


# ----------------------------------------------------------------------
# Per-account rate limiting
#
# The middleware already limits per address, which is the only identity an
# anonymous request has. These add the account dimension: an address is a rough
# proxy for a person, and everyone behind one office NAT should not share one
# budget for the endpoints that cost an upstream call.
# ----------------------------------------------------------------------
async def enforce_user_rate_limit(
    request: Request, user: ActiveUserDep, limiter: RateLimiterDep
) -> None:
    """Count this request against the caller's ordinary allowance.

    Args:
        request: The request being handled, used for the route template.
        user: The signed-in account.
        limiter: The Redis-backed limiter.

    Raises:
        TooManyRequestsError: When the account is over its allowance.
    """
    await _enforce(request, user, limiter, limiter.default_policy)


async def enforce_ai_rate_limit(
    request: Request, user: ActiveUserDep, limiter: RateLimiterDep
) -> None:
    """Count this request against the caller's tighter upstream allowance.

    Applied to the endpoints that spend money per call — chat, search and
    nearby lookups — where the ordinary allowance would be far too generous.

    Args:
        request: The request being handled, used for the route template.
        user: The signed-in account.
        limiter: The Redis-backed limiter.

    Raises:
        TooManyRequestsError: When the account is over its allowance.
    """
    await _enforce(request, user, limiter, limiter.ai_policy)


async def _enforce(
    request: Request, user: User, limiter: RateLimiter, policy: RateLimitPolicy
) -> None:
    """Count one request against an account, raising when it is over budget."""
    result = await limiter.check(
        subject=str(user.id),
        subject_kind=RateLimitSubject.USER,
        endpoint=route_template(request),
        policy=policy,
    )
    request.state.user_rate_limit = result
    if not result.allowed:
        raise TooManyRequestsError(
            f"You have reached the limit of {result.limit} request(s) per "
            f"{result.window.value}. Retry in {result.retry_after} second(s).",
            headers={RETRY_AFTER_HEADER: str(result.retry_after), **result.headers()},
            details={"limit": result.limit, "window": result.window.value},
        )


UserRateLimitDep = Depends(enforce_user_rate_limit)
"""Router-level dependency applying the ordinary per-account allowance."""

AIRateLimitDep = Depends(enforce_ai_rate_limit)
"""Router-level dependency applying the tighter per-account upstream allowance."""


__all__ = [
    "AIRateLimitDep",
    "ActiveUserDep",
    "AdminServiceDep",
    "AuthServiceDep",
    "BearerCredentialsDep",
    "BusinessRankingServiceDep",
    "BusinessSearchRepositoryDep",
    "CacheServiceDep",
    "ChatServiceDep",
    "ClientIPDep",
    "ConversationRepositoryDep",
    "ConversationServiceDep",
    "CurrentUserDep",
    "DBSessionDep",
    "DashboardServiceDep",
    "FavoriteRepositoryDep",
    "FavoriteServiceDep",
    "FileStorageDep",
    "GeocodingServiceDep",
    "GroqServiceDep",
    "HealthServiceDep",
    "LocationCacheRepositoryDep",
    "LocationCacheServiceDep",
    "LocationServiceDep",
    "MessageRepositoryDep",
    "MessageServiceDep",
    "MetricsServiceDep",
    "NearbyBusinessServiceDep",
    "NominatimServiceDep",
    "OptionalUserDep",
    "OverpassServiceDep",
    "PaginationDep",
    "PlaceIntentServiceDep",
    "PromptBuilderDep",
    "RateLimiterDep",
    "RedisDep",
    "RequestIDDep",
    "RequestQueueServiceDep",
    "ReverseGeocodingServiceDep",
    "SearchCacheServiceDep",
    "SearchDecisionServiceDep",
    "SearchHistoryRepositoryDep",
    "SearchRankingServiceDep",
    "SearchServiceDep",
    "SessionFactoryDep",
    "SettingsDep",
    "SuperuserDep",
    "TavilyServiceDep",
    "TokenPayloadDep",
    "TokenServiceDep",
    "UserAgentDep",
    "UserRateLimitDep",
    "UserRepositoryDep",
    "UserServiceDep",
    "bearer_scheme",
    "enforce_ai_rate_limit",
    "enforce_user_rate_limit",
    "get_access_token_payload",
    "get_ai_client",
    "get_auth_service",
    "get_business_ranking_service",
    "get_business_search_repository",
    "get_chat_service",
    "get_conversation_repository",
    "get_conversation_service",
    "get_current_active_user",
    "get_current_superuser",
    "get_current_user",
    "get_favorite_repository",
    "get_file_storage",
    "get_geocoder",
    "get_geocoding_service",
    "get_health_service",
    "get_location_cache_repository",
    "get_location_cache_service",
    "get_location_service",
    "get_message_repository",
    "get_message_service",
    "get_nearby_business_service",
    "get_optional_current_user",
    "get_pagination_params",
    "get_place_intent_service",
    "get_place_provider",
    "get_request_id_dep",
    "get_reverse_geocoding_service",
    "get_search_cache_service",
    "get_search_decision_service",
    "get_search_history_repository",
    "get_search_provider",
    "get_search_ranking_service",
    "get_search_service",
    "get_session_factory",
    "get_system_prompt_builder",
    "get_token_service",
    "get_user_agent",
    "get_user_repository",
    "get_user_service",
    "repository_provider",
]
