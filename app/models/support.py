"""Customer-support records: tickets, complaints and refund requests.

A ticket is the spine. A complaint and a refund request each *attach* to one,
so that however a conversation starts there is a single reference number a
customer can quote and a single row an agent can work from.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import (
    ComplaintStatus,
    ComplaintType,
    RefundStatus,
    TicketCategory,
    TicketPriority,
    TicketStatus,
)
from app.core.constants import (
    CURRENCY_CODE_LENGTH,
    DEFAULT_CURRENCY,
    MONEY_PRECISION,
    MONEY_SCALE,
    OWNER_NAME_MAX_LENGTH,
    TICKET_NUMBER_MAX_LENGTH,
    TICKET_SUBJECT_MAX_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.ticket_reply import TicketReply
    from app.models.user import User


class SupportTicket(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A request for help raised against an account.

    ``ticket_number`` is the reference a customer quotes. It is unique and
    generated separately from the primary key so it can stay short and
    pronounceable over a phone line, which a UUID is not.
    """

    __tablename__ = "support_tickets"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account that raised the ticket.",
    )
    ticket_number: Mapped[str] = mapped_column(
        String(TICKET_NUMBER_MAX_LENGTH),
        nullable=False,
        unique=True,
        index=True,
        doc="Human-quotable reference, e.g. `QRY-8F3A21`.",
    )
    category: Mapped[TicketCategory] = mapped_column(
        enum_column(TicketCategory, "ticket_category"),
        nullable=False,
        index=True,
        doc="Subject area the ticket belongs to.",
    )
    priority: Mapped[TicketPriority] = mapped_column(
        enum_column(TicketPriority, "ticket_priority"),
        nullable=False,
        default=TicketPriority.NORMAL,
        server_default=TicketPriority.NORMAL.value,
        index=True,
        doc="How urgently the ticket needs attention.",
    )
    status: Mapped[TicketStatus] = mapped_column(
        enum_column(TicketStatus, "ticket_status"),
        nullable=False,
        default=TicketStatus.OPEN,
        server_default=TicketStatus.OPEN.value,
        index=True,
        doc="Where the ticket is in its lifecycle.",
    )
    subject: Mapped[str] = mapped_column(
        String(TICKET_SUBJECT_MAX_LENGTH),
        nullable=False,
        doc="One-line summary of the request.",
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="Full description of the problem.",
    )
    assigned_to: Mapped[str | None] = mapped_column(
        String(OWNER_NAME_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Agent handling the ticket, when one has picked it up.",
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the ticket reached a terminal status, in UTC.",
    )
    escalated: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the ticket has been handed to a human agent.",
    )

    user: Mapped[User] = relationship(back_populates="support_tickets", lazy="raise")
    replies: Mapped[list[TicketReply]] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="TicketReply.created_at",
        lazy="raise",
    )
    complaints: Mapped[list[Complaint]] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )
    refund_requests: Mapped[list[RefundRequest]] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )

    __table_args__ = (
        # "My tickets, newest first" and "the open queue" are the two listings
        # that exist, and this serves both.
        Index("ix_support_tickets_user_status_created", "user_id", "status", "created_at"),
        Index("ix_support_tickets_status_priority", "status", "priority"),
        Index("ix_support_tickets_created_at", "created_at"),
    )

    @property
    def is_open(self) -> bool:
        """Whether the ticket still needs work."""
        return not self.status.is_terminal

    def resolve(self, *, status: TicketStatus = TicketStatus.RESOLVED) -> None:
        """Close the ticket and stamp when it happened.

        Args:
            status: Terminal status to record.
        """
        self.status = status
        self.resolved_at = utc_now()

    def __repr__(self) -> str:
        """Return a debug representation including the customer reference."""
        return f"<SupportTicket number={self.ticket_number!r} status={self.status.value!r}>"


class Complaint(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A grievance recorded against the service, attached to a ticket."""

    __tablename__ = "complaints"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account that submitted the complaint.",
    )
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("support_tickets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Ticket tracking this complaint.",
    )
    complaint_type: Mapped[ComplaintType] = mapped_column(
        enum_column(ComplaintType, "complaint_type"),
        nullable=False,
        index=True,
        doc="What the complaint is about.",
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="The complaint in the customer's own words.",
    )
    status: Mapped[ComplaintStatus] = mapped_column(
        enum_column(ComplaintStatus, "complaint_status"),
        nullable=False,
        default=ComplaintStatus.SUBMITTED,
        server_default=ComplaintStatus.SUBMITTED.value,
        index=True,
        doc="Where the complaint is in its review.",
    )
    resolution: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        default=None,
        doc="What was done about it, once it has been reviewed.",
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the complaint was closed, in UTC.",
    )

    user: Mapped[User] = relationship(back_populates="complaints", lazy="raise")
    ticket: Mapped[SupportTicket] = relationship(back_populates="complaints", lazy="raise")

    __table_args__ = (
        Index("ix_complaints_user_created", "user_id", "created_at"),
        Index("ix_complaints_status_type", "status", "complaint_type"),
    )

    def resolve(self, resolution: str, *, status: ComplaintStatus) -> None:
        """Close the complaint with an outcome.

        Args:
            resolution: What was done about it.
            status: Terminal status to record.
        """
        self.resolution = resolution
        self.status = status
        self.resolved_at = utc_now()

    def __repr__(self) -> str:
        """Return a debug representation including the type and status."""
        return f"<Complaint id={self.id!r} type={self.complaint_type.value!r}>"


class RefundRequest(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A request to return money, attached to a ticket.

    The amount is ``NUMERIC``, never a float: this value is quoted back to a
    customer and would eventually be reconciled against a payment processor,
    and binary rounding has no place in either.
    """

    __tablename__ = "refund_requests"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account requesting the refund.",
    )
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("support_tickets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Ticket tracking this request.",
    )
    amount: Mapped[Decimal] = mapped_column(
        Numeric(precision=MONEY_PRECISION, scale=MONEY_SCALE),
        nullable=False,
        doc="Amount requested back.",
    )
    currency: Mapped[str] = mapped_column(
        String(CURRENCY_CODE_LENGTH),
        nullable=False,
        default=DEFAULT_CURRENCY,
        server_default=DEFAULT_CURRENCY,
        doc="ISO 4217 currency code the amount is quoted in.",
    )
    reason: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="Why the refund is being asked for.",
    )
    status: Mapped[RefundStatus] = mapped_column(
        enum_column(RefundStatus, "refund_status"),
        nullable=False,
        default=RefundStatus.PENDING,
        server_default=RefundStatus.PENDING.value,
        index=True,
        doc="Where the request is in its workflow.",
    )
    decision_note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        default=None,
        doc="Explanation recorded when the request was approved or rejected.",
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the request reached a terminal status, in UTC.",
    )

    user: Mapped[User] = relationship(back_populates="refund_requests", lazy="raise")
    ticket: Mapped[SupportTicket] = relationship(back_populates="refund_requests", lazy="raise")

    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("char_length(currency) = 3", name="currency_code_length"),
        Index("ix_refund_requests_user_created", "user_id", "created_at"),
        Index("ix_refund_requests_status_created", "status", "created_at"),
    )

    @property
    def is_open(self) -> bool:
        """Whether the request is still being worked on."""
        return not self.status.is_terminal

    def decide(self, status: RefundStatus, *, note: str | None = None) -> None:
        """Record a decision on the request.

        Args:
            status: New status.
            note: Optional explanation of the decision.
        """
        self.status = status
        self.decision_note = note
        if status.is_terminal:
            self.processed_at = utc_now()

    def __repr__(self) -> str:
        """Return a debug representation including the amount and status."""
        return f"<RefundRequest id={self.id!r} amount={self.amount!s} status={self.status.value!r}>"


__all__ = ["Complaint", "RefundRequest", "SupportTicket"]
