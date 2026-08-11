"""ORM models.

Every model module must be imported here so that Alembic autogeneration and
SQLAlchemy's mapper configuration see the complete metadata.
"""

from __future__ import annotations

from app.models.activity import Activity
from app.models.ai_usage import AIUsage
from app.models.auth_token import PasswordResetToken, RefreshToken
from app.models.base import Base, SoftDeleteMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.business_search import BusinessSearch
from app.models.conversation import Conversation
from app.models.email_log import EmailLog
from app.models.favorite import Favorite
from app.models.generated_image import GeneratedImage
from app.models.location_cache import LocationCache
from app.models.message import Message
from app.models.mixins import (
    CacheEntryMixin,
    CoordinatesMixin,
    RequiredCoordinatesMixin,
    coordinate_constraints,
    enum_column,
)
from app.models.notification import Notification
from app.models.otp import OneTimeCode
from app.models.property import Property
from app.models.property_image import PropertyImage
from app.models.search_history import SearchHistory
from app.models.support import Complaint, RefundRequest, SupportTicket
from app.models.ticket_reply import TicketReply
from app.models.user import User
from app.models.user_settings import UserSettings
from app.models.visit import PropertyVisit

__all__ = [
    "AIUsage",
    "Activity",
    "Base",
    "BusinessSearch",
    "CacheEntryMixin",
    "Complaint",
    "Conversation",
    "CoordinatesMixin",
    "EmailLog",
    "Favorite",
    "GeneratedImage",
    "LocationCache",
    "Message",
    "Notification",
    "OneTimeCode",
    "PasswordResetToken",
    "Property",
    "PropertyImage",
    "PropertyVisit",
    "RefreshToken",
    "RefundRequest",
    "RequiredCoordinatesMixin",
    "SearchHistory",
    "SoftDeleteMixin",
    "SupportTicket",
    "TicketReply",
    "TimestampMixin",
    "UUIDPrimaryKeyMixin",
    "User",
    "UserSettings",
    "coordinate_constraints",
    "enum_column",
]
