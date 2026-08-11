"""Data-access layer implementing the repository pattern."""

from __future__ import annotations

from app.repositories.auth_token_repository import (
    PasswordResetRepository,
    RefreshTokenRepository,
)
from app.repositories.base import BaseRepository, Filters
from app.repositories.business_search_repository import BusinessSearchRepository
from app.repositories.cache import BaseCacheRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.email_repository import OneTimeCodeRepository
from app.repositories.favorite_repository import FavoriteRepository
from app.repositories.filters import (
    FilterCondition,
    FilterOperator,
    apply_filters,
    build_search_clause,
)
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

__all__ = [
    "AIUsageRepository",
    "ActivityRepository",
    "BaseCacheRepository",
    "BaseRepository",
    "BusinessSearchRepository",
    "ComplaintRepository",
    "ConversationRepository",
    "FavoriteRepository",
    "FilterCondition",
    "FilterOperator",
    "Filters",
    "GeneratedImageRepository",
    "LocationCacheRepository",
    "MessageRepository",
    "NotificationRepository",
    "OneTimeCodeRepository",
    "PasswordResetRepository",
    "PropertyImageRepository",
    "PropertyRepository",
    "RefreshTokenRepository",
    "RefundRepository",
    "SearchHistoryRepository",
    "SupportTicketRepository",
    "UserRepository",
    "UserSettingsRepository",
    "VisitRepository",
    "apply_filters",
    "build_search_clause",
]
