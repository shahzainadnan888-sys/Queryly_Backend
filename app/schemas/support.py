"""Request and response schemas for customer support, FAQs and the company."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import Field

from app.common.enums import (
    ComplaintStatus,
    ComplaintType,
    RefundStatus,
    SupportIntent,
    TicketCategory,
    TicketPriority,
    TicketStatus,
)
from app.core.constants import (
    DEFAULT_CURRENCY,
    SUPPORT_TEXT_MAX_LENGTH,
    TICKET_SUBJECT_MAX_LENGTH,
)
from app.schemas.common import BaseSchema, EntitySchema


# ----------------------------------------------------------------------
# Tickets
# ----------------------------------------------------------------------
class TicketCreate(BaseSchema):
    """Payload accepted when raising a support ticket."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "category": "payment_issue",
                "subject": "Token payment not showing against my booking",
                "description": (
                    "I transferred the token on Monday and the booking still "
                    "shows as unpaid. Reference TRX-4471."
                ),
            }
        }
    }

    category: TicketCategory = Field(description="Subject area of the ticket.")
    subject: str = Field(
        min_length=3, max_length=TICKET_SUBJECT_MAX_LENGTH, description="One-line summary."
    )
    description: str = Field(
        min_length=10,
        max_length=SUPPORT_TEXT_MAX_LENGTH,
        description="Full description of the problem.",
    )
    priority: TicketPriority | None = Field(
        default=None,
        description=(
            "Explicit priority. Omit to let the category decide, which raises "
            "payment and refund tickets above normal automatically."
        ),
    )


class TicketResponse(EntitySchema):
    """A raised support ticket."""

    ticket_number: str = Field(description="Reference to quote, e.g. `QRY-8F3A21`.")
    category: TicketCategory = Field(description="Subject area.")
    priority: TicketPriority = Field(description="How urgently it needs attention.")
    status: TicketStatus = Field(description="Where it is in its lifecycle.")
    subject: str = Field(description="One-line summary.")
    description: str = Field(description="Full description.")
    assigned_to: str | None = Field(default=None, description="Agent handling it.")
    escalated: bool = Field(description="Whether it has been passed to a human.")
    resolved_at: datetime | None = Field(default=None, description="When it was closed, UTC.")


class EscalationRequest(BaseSchema):
    """Payload accepted when asking for a human agent."""

    ticket_id: UUID | None = Field(
        default=None,
        description=(
            "Ticket to escalate. Omit and a new one is raised, so a customer "
            "who has not filed anything yet can still reach a person."
        ),
    )
    reason: str | None = Field(
        default=None,
        max_length=SUPPORT_TEXT_MAX_LENGTH,
        description="Why the assistant could not help.",
    )


class EscalationResponse(BaseSchema):
    """The outcome of escalating to a human agent."""

    ticket: TicketResponse = Field(description="The ticket a person will pick up.")
    reference: str = Field(description="Reference to quote when following up.")
    estimated_wait_minutes: int = Field(
        ge=0, description="Expected wait during office hours, in minutes."
    )
    message: str = Field(description="What to tell the customer.")


# ----------------------------------------------------------------------
# Complaints
# ----------------------------------------------------------------------
class ComplaintCreate(BaseSchema):
    """Payload accepted when submitting a complaint."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "complaint_type": "wrong_information",
                "description": ("The listing said three bedrooms but the flat has two."),
            }
        }
    }

    complaint_type: ComplaintType = Field(description="What the complaint is about.")
    description: str = Field(
        min_length=10,
        max_length=SUPPORT_TEXT_MAX_LENGTH,
        description="The complaint in the customer's words.",
    )
    subject: str | None = Field(
        default=None,
        max_length=TICKET_SUBJECT_MAX_LENGTH,
        description="Summary for the tracking ticket; derived from the type when omitted.",
    )
    ticket_id: UUID | None = Field(
        default=None, description="Attach to an existing ticket instead of raising one."
    )


class ComplaintResponse(EntitySchema):
    """A recorded complaint."""

    ticket_id: UUID = Field(description="Ticket tracking this complaint.")
    complaint_type: ComplaintType = Field(description="What it is about.")
    description: str = Field(description="The complaint as submitted.")
    status: ComplaintStatus = Field(description="Where it is in its review.")
    resolution: str | None = Field(default=None, description="What was done about it.")
    resolved_at: datetime | None = Field(default=None, description="When it was closed, UTC.")


# ----------------------------------------------------------------------
# Refunds
# ----------------------------------------------------------------------
class RefundCreate(BaseSchema):
    """Payload accepted when requesting a refund."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "amount": "250000",
                "currency": "PKR",
                "reason": "Cancelled the booking within the 7-day window.",
            }
        }
    }

    amount: Decimal = Field(gt=0, description="Amount asked for.")
    currency: str = Field(
        default=DEFAULT_CURRENCY,
        min_length=3,
        max_length=3,
        description="ISO 4217 currency code.",
    )
    reason: str = Field(
        min_length=10,
        max_length=SUPPORT_TEXT_MAX_LENGTH,
        description="Why the refund is being asked for.",
    )
    ticket_id: UUID | None = Field(
        default=None, description="Attach to an existing ticket instead of raising one."
    )


class RefundResponse(EntitySchema):
    """A refund request."""

    ticket_id: UUID = Field(description="Ticket tracking this request.")
    amount: Decimal = Field(description="Amount asked for.")
    currency: str = Field(description="ISO 4217 currency code.")
    reason: str = Field(description="Why it was asked for.")
    status: RefundStatus = Field(description="Where it is in the workflow.")
    decision_note: str | None = Field(default=None, description="Explanation of the decision.")
    processed_at: datetime | None = Field(default=None, description="When it settled, UTC.")


class RefundSummary(BaseSchema):
    """An account's refund position."""

    pending: int = Field(ge=0, description="Requests still awaiting a decision.")
    outstanding_amount: Decimal = Field(description="Value not yet paid back.")
    currency: str = Field(description="ISO 4217 currency code.")


# ----------------------------------------------------------------------
# Knowledge
# ----------------------------------------------------------------------
class FaqResponse(BaseSchema):
    """One answered question."""

    id: str = Field(description="Stable identifier, safe to deep-link to.")
    category: str = Field(description="Grouping in the help centre.")
    question: str = Field(description="The question.")
    answer: str = Field(description="The answer, as Markdown.")


class BranchResponse(BaseSchema):
    """One office."""

    name: str = Field(description="Name of the office.")
    city: str = Field(description="City it is in.")
    address: str = Field(description="Street address.")
    phone: str = Field(description="Contact number.")
    latitude: float = Field(description="Latitude in decimal degrees.")
    longitude: float = Field(description="Longitude in decimal degrees.")
    is_head_office: bool = Field(description="Whether this is the head office.")


class WorkingHoursResponse(BaseSchema):
    """Opening hours for one span of days."""

    days: str = Field(description="Span of days, e.g. `Monday - Friday`.")
    opens: str | None = Field(default=None, description="Opening time, or `null` when closed.")
    closes: str | None = Field(default=None, description="Closing time, or `null` when closed.")
    is_closed: bool = Field(description="Whether the office is shut across this span.")


class CompanyResponse(BaseSchema):
    """The company profile."""

    name: str = Field(description="Trading name.")
    tagline: str = Field(description="Strapline.")
    description: str = Field(description="What the company does.")
    founded_year: int = Field(description="Year it was founded.")
    email: str = Field(description="General enquiries address.")
    phone: str = Field(description="Main phone number.")
    whatsapp: str = Field(description="WhatsApp number.")
    website: str = Field(description="Public website.")
    services: list[str] = Field(description="Services offered.")
    working_hours: list[WorkingHoursResponse] = Field(description="Office hours.")
    branches: list[BranchResponse] = Field(description="Offices.")
    social_links: dict[str, str] = Field(description="Social profiles, keyed by network.")
    visit_hours: list[str] = Field(description="Earliest and latest viewing times.")


class SupportIntentResponse(BaseSchema):
    """What the orchestrator made of a message.

    Exposed so a client can show why the assistant behaved as it did, and so
    the classification can be exercised without running a completion.
    """

    intent: SupportIntent = Field(description="What the message is asking for.")
    decided_by: str = Field(description="`rule` or `model`.")
    preferences: str = Field(
        description="What the conversation has established, in plain language."
    )
    context_used: bool = Field(description="Whether structured facts were gathered for the model.")


__all__ = [
    "BranchResponse",
    "CompanyResponse",
    "ComplaintCreate",
    "ComplaintResponse",
    "EscalationRequest",
    "EscalationResponse",
    "FaqResponse",
    "RefundCreate",
    "RefundResponse",
    "RefundSummary",
    "SupportIntentResponse",
    "TicketCreate",
    "TicketResponse",
    "WorkingHoursResponse",
]
