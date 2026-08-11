"""Enumerations shared by more than one layer of the application."""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    """Authorisation role held by an account.

    The role is the single source of truth for what an account may do;
    ``User.is_superuser`` is derived from it rather than stored separately, so
    the two can never disagree.
    """

    USER = "user"
    SUPPORT_AGENT = "support_agent"
    ADMIN = "admin"

    @property
    def is_staff(self) -> bool:
        """Whether the role may act on other people's support records."""
        return self in _STAFF_ROLES

    @property
    def is_admin(self) -> bool:
        """Whether the role holds platform-wide privileges."""
        return self is UserRole.ADMIN


#: Roles allowed to read and act on support records they do not own.
_STAFF_ROLES: frozenset[UserRole] = frozenset({UserRole.SUPPORT_AGENT, UserRole.ADMIN})


class Theme(StrEnum):
    """Colour scheme a user has selected for the interface."""

    LIGHT = "light"
    DARK = "dark"
    SYSTEM = "system"


class ImageQuality(StrEnum):
    """Fidelity requested from the image-generation provider."""

    LOW = "low"
    STANDARD = "standard"
    HIGH = "high"


# ----------------------------------------------------------------------
# Email
# ----------------------------------------------------------------------
class OtpPurpose(StrEnum):
    """What presenting a one-time code authorises."""

    EMAIL_VERIFICATION = "email_verification"


class EmailType(StrEnum):
    """Which message a delivery attempt was for.

    Recorded on every attempt so failures can be attributed to a template
    rather than to "email" in general — a bounce rate that is entirely one
    message is a different problem from one spread across all of them.
    """

    VERIFICATION_OTP = "verification_otp"
    WELCOME = "welcome"
    # An email type, not a credential.
    PASSWORD_RESET = "password_reset"  # noqa: S105
    LOGIN_ALERT = "login_alert"
    BOOKING_CONFIRMATION = "booking_confirmation"
    BOOKING_CANCELLED = "booking_cancelled"
    BOOKING_STATUS = "booking_status"
    CONTACT_OWNER = "contact_owner"
    SUPPORT_TICKET = "support_ticket"
    #: The same ticket, announced to the support inbox rather than to the
    #: customer. A separate type because it goes somewhere else and says
    #: different things — and because "did support get told" is a question the
    #: delivery log has to be able to answer on its own.
    SUPPORT_TICKET_ADMIN = "support_ticket_admin"
    SUPPORT_REPLY = "support_reply"
    WEEKLY_RECOMMENDATIONS = "weekly_recommendations"
    COME_BACK = "come_back"
    MISS_YOU = "miss_you"


class EmailStatus(StrEnum):
    """Where a delivery attempt ended up."""

    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"

    @property
    def is_terminal(self) -> bool:
        """Whether no further attempt will be made."""
        return self is not EmailStatus.PENDING


#: Messages a user may switch off. Everything absent from this set is
#: transactional — a password reset or a login alert is a security notice, and
#: a preference must not be able to suppress it.
OPTIONAL_EMAIL_TYPES: frozenset[EmailType] = frozenset(
    {
        EmailType.WEEKLY_RECOMMENDATIONS,
        EmailType.COME_BACK,
        EmailType.MISS_YOU,
    }
)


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


# ----------------------------------------------------------------------
# Real estate
# ----------------------------------------------------------------------
class PropertyType(StrEnum):
    """Physical kind of a listed property."""

    APARTMENT = "apartment"
    HOUSE = "house"
    VILLA = "villa"
    PLOT = "plot"
    OFFICE = "office"
    SHOP = "shop"
    WAREHOUSE = "warehouse"

    @property
    def is_commercial(self) -> bool:
        """Whether the type is a commercial rather than a residential unit."""
        return self in _COMMERCIAL_PROPERTY_TYPES

    @property
    def is_residential(self) -> bool:
        """Whether the type is somewhere a household would live."""
        return self in _RESIDENTIAL_PROPERTY_TYPES


#: Property types let to businesses rather than households.
_COMMERCIAL_PROPERTY_TYPES: frozenset[PropertyType] = frozenset(
    {PropertyType.OFFICE, PropertyType.SHOP, PropertyType.WAREHOUSE}
)

#: Property types a household would occupy. Plots are neither: an empty plot
#: has no dwelling on it yet, so it is excluded from both groupings.
_RESIDENTIAL_PROPERTY_TYPES: frozenset[PropertyType] = frozenset(
    {PropertyType.APARTMENT, PropertyType.HOUSE, PropertyType.VILLA}
)


class ListingType(StrEnum):
    """Whether a property is offered for sale or for rent."""

    SALE = "sale"
    RENT = "rent"


class PropertyStatus(StrEnum):
    """Availability of a listed property."""

    AVAILABLE = "available"
    RESERVED = "reserved"
    SOLD = "sold"
    RENTED = "rented"
    OFF_MARKET = "off_market"

    @property
    def is_available(self) -> bool:
        """Whether the property can still be transacted on."""
        return self is PropertyStatus.AVAILABLE


class FurnishingStatus(StrEnum):
    """How much furniture a property comes with."""

    UNFURNISHED = "unfurnished"
    SEMI_FURNISHED = "semi_furnished"
    FURNISHED = "furnished"


class VisitStatus(StrEnum):
    """Lifecycle of a scheduled property viewing."""

    SCHEDULED = "scheduled"
    CONFIRMED = "confirmed"
    RESCHEDULED = "rescheduled"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    NO_SHOW = "no_show"

    @property
    def is_open(self) -> bool:
        """Whether the visit is still expected to happen."""
        return self in _OPEN_VISIT_STATUSES


#: Visit statuses that still occupy a slot in the calendar.
_OPEN_VISIT_STATUSES: frozenset[VisitStatus] = frozenset(
    {VisitStatus.SCHEDULED, VisitStatus.CONFIRMED, VisitStatus.RESCHEDULED}
)


class TicketCategory(StrEnum):
    """Subject area a support ticket belongs to."""

    BOOKING_ISSUE = "booking_issue"
    PAYMENT_ISSUE = "payment_issue"
    PROPERTY_ISSUE = "property_issue"
    REFUND = "refund"
    COMPLAINT = "complaint"
    TECHNICAL_ISSUE = "technical_issue"
    OTHER = "other"


class TicketPriority(StrEnum):
    """How urgently a ticket needs attention."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class TicketStatus(StrEnum):
    """Lifecycle of a support ticket."""

    OPEN = "open"
    PENDING = "pending"
    RESOLVED = "resolved"
    CLOSED = "closed"

    @property
    def is_terminal(self) -> bool:
        """Whether the ticket has reached a final state."""
        return self in _CLOSED_TICKET_STATUSES


#: Ticket statuses after which no further work is expected.
_CLOSED_TICKET_STATUSES: frozenset[TicketStatus] = frozenset(
    {TicketStatus.RESOLVED, TicketStatus.CLOSED}
)


class ComplaintType(StrEnum):
    """What a complaint is about."""

    WRONG_INFORMATION = "wrong_information"
    AGENT_BEHAVIOUR = "agent_behaviour"
    LATE_RESPONSE = "late_response"
    PAYMENT_ISSUE = "payment_issue"
    BOOKING_ISSUE = "booking_issue"
    PROPERTY_CONDITION = "property_condition"
    OTHER = "other"


class ComplaintStatus(StrEnum):
    """Lifecycle of a complaint."""

    SUBMITTED = "submitted"
    UNDER_REVIEW = "under_review"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class RefundStatus(StrEnum):
    """Lifecycle of a refund request."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    PROCESSING = "processing"
    COMPLETED = "completed"

    @property
    def is_terminal(self) -> bool:
        """Whether the request has reached a final state."""
        return self in _CLOSED_REFUND_STATUSES


#: Refund statuses that no longer change on their own.
_CLOSED_REFUND_STATUSES: frozenset[RefundStatus] = frozenset(
    {RefundStatus.REJECTED, RefundStatus.COMPLETED}
)


class SupportIntent(StrEnum):
    """What a customer-support message is asking the assistant to do.

    The orchestrator classifies each message into one of these before it builds
    the prompt, so the model is given exactly the structured context the intent
    needs and nothing else.
    """

    FAQ = "faq"
    PROPERTY_SEARCH = "property_search"
    RECOMMENDATION = "recommendation"
    PROPERTY_DETAILS = "property_details"
    SCHEDULE_VISIT = "schedule_visit"
    SUPPORT_TICKET = "support_ticket"
    COMPLAINT = "complaint"
    REFUND = "refund"
    HUMAN_AGENT = "human_agent"
    COMPANY_INFO = "company_info"
    GENERAL = "general"


# ----------------------------------------------------------------------
# Notifications and activity
# ----------------------------------------------------------------------
class NotificationCategory(StrEnum):
    """Broad grouping used to filter a user's notification feed."""

    CHAT = "chat"
    SEARCH = "search"
    PROPERTY = "property"
    SUPPORT = "support"
    ACCOUNT = "account"
    SYSTEM = "system"
    IMAGE = "image"


class NotificationPriority(StrEnum):
    """How prominently a notification should be surfaced."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    CRITICAL = "critical"


class NotificationType(StrEnum):
    """The specific event a notification reports."""

    CHAT_COMPLETED = "chat_completed"
    CHAT_FAILED = "chat_failed"
    SEARCH_COMPLETED = "search_completed"
    PROPERTY_VISIT_SCHEDULED = "property_visit_scheduled"
    VISIT_CANCELLED = "visit_cancelled"
    SUPPORT_TICKET_CREATED = "support_ticket_created"
    SUPPORT_TICKET_UPDATED = "support_ticket_updated"
    COMPLAINT_CREATED = "complaint_created"
    REFUND_REQUESTED = "refund_requested"
    REFUND_APPROVED = "refund_approved"
    REFUND_REJECTED = "refund_rejected"
    ACCOUNT_UPDATED = "account_updated"
    # Event names, not credentials.
    PASSWORD_CHANGED = "password_changed"  # noqa: S105
    AVATAR_UPDATED = "avatar_updated"
    THEME_CHANGED = "theme_changed"
    ACCENT_CHANGED = "accent_changed"
    IMAGE_GENERATED = "image_generated"
    SYSTEM_ANNOUNCEMENT = "system_announcement"
    AI_ERROR = "ai_error"
    WEB_SEARCH_ERROR = "web_search_error"
    NEARBY_SEARCH_ERROR = "nearby_search_error"


class ActivityType(StrEnum):
    """An auditable action a user took."""

    USER_REGISTERED = "user_registered"
    LOGIN = "login"
    LOGOUT = "logout"
    CHAT_STARTED = "chat_started"
    MESSAGE_SENT = "message_sent"
    IMAGE_GENERATED = "image_generated"
    PROPERTY_SEARCH = "property_search"
    NEARBY_SEARCH = "nearby_search"
    WEB_SEARCH = "web_search"
    VISIT_SCHEDULED = "visit_scheduled"
    PROPERTY_ENQUIRY = "property_enquiry"
    SUPPORT_TICKET = "support_ticket"
    COMPLAINT = "complaint"
    REFUND = "refund"
    PROFILE_UPDATED = "profile_updated"
    AVATAR_CHANGED = "avatar_changed"
    # Event names, not credentials.
    PASSWORD_CHANGED = "password_changed"  # noqa: S105
    THEME_CHANGED = "theme_changed"
    ACCENT_CHANGED = "accent_changed"
    ONBOARDING_COMPLETED = "onboarding_completed"
    ACCOUNT_DELETED = "account_deleted"


# ----------------------------------------------------------------------
# Uploads and image generation
# ----------------------------------------------------------------------
class UploadKind(StrEnum):
    """Which storage folder an uploaded file belongs in."""

    AVATAR = "avatar"
    ATTACHMENT = "attachment"
    GENERATED_IMAGE = "generated_image"
    PROPERTY_IMAGE = "property_image"
    TEMPORARY = "temporary"


class ImageProvider(StrEnum):
    """Backend that fulfils an image-generation request."""

    POLLINATIONS = "pollinations"
    OPENAI = "openai"
    FLUX = "flux"
    STABLE_DIFFUSION = "stable_diffusion"
    COMFYUI = "comfyui"


class ImageStatus(StrEnum):
    """Lifecycle of an image-generation job."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


__all__ = [
    "OPTIONAL_EMAIL_TYPES",
    "ActivityType",
    "CacheNamespace",
    "CacheProvider",
    "ComplaintStatus",
    "ComplaintType",
    "EmailStatus",
    "EmailType",
    "FavoriteType",
    "FurnishingStatus",
    "ImageProvider",
    "ImageQuality",
    "ImageStatus",
    "ListingType",
    "MessageRole",
    "NotificationCategory",
    "NotificationPriority",
    "NotificationType",
    "OrderDirection",
    "OtpPurpose",
    "PropertyStatus",
    "PropertyType",
    "RefundStatus",
    "SearchType",
    "ServiceState",
    "SupportIntent",
    "Theme",
    "TicketCategory",
    "TicketPriority",
    "TicketStatus",
    "UploadKind",
    "UserRole",
    "VisitStatus",
]
