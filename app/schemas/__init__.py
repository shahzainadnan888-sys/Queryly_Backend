"""Pydantic schemas shared by the API and service layers."""

from __future__ import annotations

from app.schemas.business_search import (
    BusinessSearchCreate,
    BusinessSearchCreateInternal,
    BusinessSearchInternal,
    BusinessSearchResponse,
    BusinessSearchUpdate,
)
from app.schemas.common import (
    BaseSchema,
    CoordinatesSchema,
    EntitySchema,
    IdentifiedMixin,
    Message,
    TimestampMixin,
)
from app.schemas.conversation import (
    ConversationCreate,
    ConversationCreateInternal,
    ConversationInternal,
    ConversationResponse,
    ConversationUpdate,
    ConversationWithMessages,
)
from app.schemas.favorite import (
    FavoriteCreate,
    FavoriteCreateInternal,
    FavoriteInternal,
    FavoriteResponse,
    FavoriteUpdate,
)
from app.schemas.health import (
    ComponentHealth,
    HealthCheck,
    LivenessCheck,
    ServiceInfo,
    VersionInfo,
)
from app.schemas.location_cache import (
    LocationCacheCreate,
    LocationCacheCreateInternal,
    LocationCacheInternal,
    LocationCacheResponse,
    LocationCacheUpdate,
)
from app.schemas.message import (
    MessageBulkCreate,
    MessageCreate,
    MessageCreateInternal,
    MessageInternal,
    MessageResponse,
    MessageUpdate,
)
from app.schemas.pagination import Page, PageMeta, PaginationParams, SortOrder
from app.schemas.response import APIResponse, ErrorDetail, ErrorInfo, ErrorResponse
from app.schemas.search_history import (
    SearchHistoryCreate,
    SearchHistoryCreateInternal,
    SearchHistoryInternal,
    SearchHistoryResponse,
    SearchHistoryStats,
    SearchHistoryUpdate,
)
from app.schemas.user import (
    UserCreate,
    UserCreateInternal,
    UserInternal,
    UserResponse,
    UserSummary,
    UserUpdate,
    UserUpdateInternal,
)

__all__ = [
    "APIResponse",
    "BaseSchema",
    "BusinessSearchCreate",
    "BusinessSearchCreateInternal",
    "BusinessSearchInternal",
    "BusinessSearchResponse",
    "BusinessSearchUpdate",
    "ComponentHealth",
    "ConversationCreate",
    "ConversationCreateInternal",
    "ConversationInternal",
    "ConversationResponse",
    "ConversationUpdate",
    "ConversationWithMessages",
    "CoordinatesSchema",
    "EntitySchema",
    "ErrorDetail",
    "ErrorInfo",
    "ErrorResponse",
    "FavoriteCreate",
    "FavoriteCreateInternal",
    "FavoriteInternal",
    "FavoriteResponse",
    "FavoriteUpdate",
    "HealthCheck",
    "IdentifiedMixin",
    "LivenessCheck",
    "LocationCacheCreate",
    "LocationCacheCreateInternal",
    "LocationCacheInternal",
    "LocationCacheResponse",
    "LocationCacheUpdate",
    "Message",
    "MessageBulkCreate",
    "MessageCreate",
    "MessageCreateInternal",
    "MessageInternal",
    "MessageResponse",
    "MessageUpdate",
    "Page",
    "PageMeta",
    "PaginationParams",
    "SearchHistoryCreate",
    "SearchHistoryCreateInternal",
    "SearchHistoryInternal",
    "SearchHistoryResponse",
    "SearchHistoryStats",
    "SearchHistoryUpdate",
    "ServiceInfo",
    "SortOrder",
    "TimestampMixin",
    "UserCreate",
    "UserCreateInternal",
    "UserInternal",
    "UserResponse",
    "UserSummary",
    "UserUpdate",
    "UserUpdateInternal",
    "VersionInfo",
]
