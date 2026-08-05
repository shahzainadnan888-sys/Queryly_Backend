"""Request and response schemas for verification codes, replies and enquiries.

A code is never echoed back. ``OtpIssued`` reports only how long the code lasts
and when another may be asked for — enough for a client to run a countdown,
nothing an attacker who can see the response could use.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import Field, field_validator

from app.common.enums import EmailStatus, EmailType, OtpPurpose
from app.core.constants import (
    OTP_LENGTH,
    SUPPORT_TEXT_MAX_LENGTH,
)
from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import Email, FullName


# ----------------------------------------------------------------------
# One-time codes
# ----------------------------------------------------------------------
class OtpVerifyRequest(BaseSchema):
    """A code as the user typed it."""

    model_config = BaseSchema.model_config | {"json_schema_extra": {"example": {"code": "048213"}}}

    code: str = Field(
        min_length=OTP_LENGTH,
        # Slack for separators, not for longer codes: people paste "048 213"
        # out of a mail client and the exact length is settled below, after
        # those have been stripped. A tight bound here would reject the paste
        # before the validator ever saw it.
        max_length=OTP_LENGTH * 2,
        description=f"The {OTP_LENGTH}-digit code from the email.",
    )

    @field_validator("code")
    @classmethod
    def _digits_only(cls, value: str) -> str:
        """Reject anything that is not the digits of a code.

        People paste codes with spaces in them, so those are stripped rather
        than refused; anything else is a typo worth reporting as one.
        """
        cleaned = value.replace(" ", "").replace("-", "")
        if not cleaned.isdigit() or len(cleaned) != OTP_LENGTH:
            raise ValueError(f"The code is {OTP_LENGTH} digits.")
        return cleaned


class OtpIssued(BaseSchema):
    """Confirmation that a code was sent, and its lifetime.

    The code itself is **not** here, in any environment. A field that carries
    it in development is a field somebody eventually reads in production.
    """

    email: str = Field(description="Address the code was sent to, partly masked.")
    purpose: OtpPurpose = Field(description="Which flow this code completes.")
    expires_in: int = Field(description="Seconds until the code stops working.")
    resend_after: int = Field(
        description="Seconds a caller must wait before requesting another code."
    )
    delivery_pending: bool = Field(
        default=True,
        description=(
            "Always true: the message is handed to a background task, so a "
            "successful response means the code was issued and queued, not "
            "that it has landed in the mailbox yet."
        ),
    )


class EmailChangeRequest(BaseSchema):
    """The address an account wants to move to."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {"example": {"new_email": "new.address@example.com"}}
    }

    new_email: Email = Field(description="Address to move the account to.")


class EmailChangeStatus(BaseSchema):
    """Where an address change has got to."""

    current_email: str = Field(description="Address currently on the account.")
    pending_email: str | None = Field(
        default=None, description="Address awaiting confirmation, when one is."
    )


# ----------------------------------------------------------------------
# Ticket replies
# ----------------------------------------------------------------------
class TicketReplyCreate(BaseSchema):
    """A message added to a support ticket."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "body": "I have attached the bank receipt for the token payment.",
                "is_internal": False,
            }
        }
    }

    body: str = Field(
        min_length=1,
        max_length=SUPPORT_TEXT_MAX_LENGTH,
        description="What to say.",
    )
    is_internal: bool = Field(
        default=False,
        description=(
            "Mark the reply as an agent-only note, never shown to the customer "
            "and never emailed. Only support staff may set this; a customer "
            "who does is refused rather than having it quietly ignored."
        ),
    )


class TicketReplyResponse(EntitySchema):
    """One message on a ticket."""

    ticket_id: UUID = Field(description="Ticket this belongs to.")
    author_id: UUID | None = Field(default=None, description="Who wrote it.")
    body: str = Field(description="What they wrote.")
    is_staff_reply: bool = Field(description="Whether a support agent wrote it.")
    is_internal: bool = Field(description="Whether it is an agent-only note.")


# ----------------------------------------------------------------------
# Property enquiries
# ----------------------------------------------------------------------
class PropertyEnquiryRequest(BaseSchema):
    """A question about a listing, for whoever is selling it."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "message": "Is the DHA Phase 6 house still available for viewing this weekend?",
                "contact_email": "buyer@example.com",
                "name": "Ayesha Khan",
            }
        }
    }

    message: str = Field(
        min_length=10,
        max_length=SUPPORT_TEXT_MAX_LENGTH,
        description="The enquiry itself.",
    )
    contact_email: Email | None = Field(
        default=None,
        description=(
            "Where the reply should go. Defaults to the signed-in account's "
            "address; supply one to be replied to somewhere else."
        ),
    )
    name: FullName | None = Field(default=None, description="Name to introduce the sender by.")


class EnquirySent(BaseSchema):
    """Confirmation that an enquiry was passed on."""

    property_id: UUID = Field(description="Listing that was asked about.")
    reply_to: str = Field(description="Address the owner has been asked to reply to.")
    detail: str = Field(description="What happened, in a sentence.")


# ----------------------------------------------------------------------
# Delivery log
# ----------------------------------------------------------------------
class EmailLogResponse(EntitySchema):
    """One delivery attempt.

    The message body is not recorded and so is not here: a support agent
    debugging a delivery needs to know what was sent and whether it arrived,
    not to be able to read somebody's password-reset link.
    """

    user_id: UUID | None = Field(default=None, description="Account it was sent to.")
    email_type: EmailType = Field(description="Which message it was.")
    recipient: str = Field(description="Address it was sent to.")
    subject: str = Field(description="Subject line.")
    status: EmailStatus = Field(description="How the attempt ended.")
    attempts: int = Field(description="How many times delivery was tried.")
    provider_message_id: str | None = Field(
        default=None, description="Resend's identifier for the message, once accepted."
    )
    error: str | None = Field(default=None, description="Why it failed, when it did.")
    sent_at: datetime | None = Field(default=None, description="When the transport accepted it.")


class EmailStatistics(BaseSchema):
    """How email delivery has been going."""

    total: int = Field(description="Attempts recorded in the window.")
    sent: int = Field(description="Accepted by the transport.")
    failed: int = Field(description="Rejected or unreachable.")
    pending: int = Field(description="Still in flight.")
    skipped: int = Field(description="Not attempted, because sending is switched off.")
    delivery_rate: float = Field(description="Share of attempts accepted, 0 to 1.")
    by_type: dict[str, int] = Field(
        default_factory=dict, description="Attempts per kind of message."
    )


class CampaignRunResponse(BaseSchema):
    """What one run of a re-engagement job did."""

    campaign: str = Field(description="Which campaign ran.")
    considered: int = Field(description="Accounts that matched the idleness criterion.")
    sent: int = Field(description="Messages queued for delivery.")
    skipped: dict[str, int] = Field(
        default_factory=dict, description="Accounts passed over, counted by reason."
    )


__all__ = [
    "CampaignRunResponse",
    "EmailChangeRequest",
    "EmailChangeStatus",
    "EmailLogResponse",
    "EmailStatistics",
    "EnquirySent",
    "OtpIssued",
    "OtpVerifyRequest",
    "PropertyEnquiryRequest",
    "TicketReplyCreate",
    "TicketReplyResponse",
]
