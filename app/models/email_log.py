"""A record of every message the platform tried to send.

Written **before** the provider is called and updated with the outcome, for the
same reason an image-generation job is: a send that dies mid-flight leaves a
record of what was attempted instead of vanishing. A delivery log that only
contains successes cannot answer the one question it exists for — why did this
person not get their email.

The recipient address is stored in the clear. It is the only way to answer
"did this reach them", and it is an address the platform already holds on the
account row.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import EmailStatus, EmailType
from app.core.constants import (
    EMAIL_MAX_LENGTH,
    NOTIFICATION_TITLE_MAX_LENGTH,
    PROVIDER_MAX_LENGTH,
    SUPPORT_TEXT_MAX_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column, json_default
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.user import User


class EmailLog(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """One attempt to deliver one message to one recipient."""

    __tablename__ = "email_logs"

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
        index=True,
        doc=(
            "Account the message was for. ``NULL`` once that account is "
            "closed, or when the recipient was never a user — a property "
            "owner receiving an enquiry, for instance. The log outlives the "
            "account so a deliverability question stays answerable."
        ),
    )
    email_type: Mapped[EmailType] = mapped_column(
        enum_column(EmailType, "email_type"),
        nullable=False,
        index=True,
        doc="Which message this was.",
    )
    recipient: Mapped[str] = mapped_column(
        String(EMAIL_MAX_LENGTH),
        nullable=False,
        index=True,
        doc="Address the message was addressed to.",
    )
    subject: Mapped[str] = mapped_column(
        String(NOTIFICATION_TITLE_MAX_LENGTH),
        nullable=False,
        doc="Subject line as sent.",
    )
    status: Mapped[EmailStatus] = mapped_column(
        enum_column(EmailStatus, "email_status"),
        nullable=False,
        default=EmailStatus.PENDING,
        server_default=EmailStatus.PENDING.value,
        index=True,
        doc="Where the attempt ended up.",
    )
    provider: Mapped[str] = mapped_column(
        String(PROVIDER_MAX_LENGTH),
        nullable=False,
        default="resend",
        server_default="resend",
        doc="Transport that carried it.",
    )
    provider_message_id: Mapped[str | None] = mapped_column(
        String(PROVIDER_MAX_LENGTH * 2),
        nullable=True,
        default=None,
        index=True,
        doc="Identifier the provider returned; quote it in a support request.",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="How many times delivery was tried.",
    )
    error: Mapped[str | None] = mapped_column(
        String(SUPPORT_TEXT_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Why the last attempt failed.",
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the provider accepted it, in UTC.",
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=json_default,
        server_default="{}",
        doc=(
            "Non-sensitive context about the send — the template used, the "
            "related record. **Never** the message body, which would put a "
            "one-time code and a reset link into the database in the clear."
        ),
    )

    user: Mapped[User | None] = relationship(back_populates="email_logs", lazy="raise")

    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        # A sent message must record when; a failure must say why.
        CheckConstraint(
            "status <> 'sent' OR sent_at IS NOT NULL",
            name="sent_has_timestamp",
        ),
        CheckConstraint(
            "status <> 'failed' OR error IS NOT NULL",
            name="failed_has_error",
        ),
        # "What did we last send this person, and when" — the query behind
        # every cooldown check and every deliverability question.
        Index("ix_email_logs_user_type_created", "user_id", "email_type", "created_at"),
        Index("ix_email_logs_status_created", "status", "created_at"),
        Index("ix_email_logs_recipient_created", "recipient", "created_at"),
    )

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------
    def mark_sent(self, message_id: str | None) -> None:
        """Record that the provider accepted the message.

        Args:
            message_id: Identifier the provider returned, when it gave one.
        """
        self.status = EmailStatus.SENT
        self.provider_message_id = message_id
        self.sent_at = utc_now()
        self.error = None

    def mark_failed(self, reason: str) -> None:
        """Record that delivery could not be completed.

        Args:
            reason: Why, as shown to an operator reading the log.
        """
        self.status = EmailStatus.FAILED
        self.error = reason[:SUPPORT_TEXT_MAX_LENGTH]

    def mark_skipped(self, reason: str) -> None:
        """Record that the message was deliberately not sent.

        Distinct from a failure: the recipient unsubscribed, or the transport
        is switched off in this environment. Nothing went wrong, and it must
        not appear in a failure rate.

        Args:
            reason: Why it was skipped.
        """
        self.status = EmailStatus.SKIPPED
        self.error = reason[:SUPPORT_TEXT_MAX_LENGTH]

    def __repr__(self) -> str:
        """Return a debug representation including the type and outcome."""
        return f"<EmailLog type={self.email_type.value!r} status={self.status.value!r}>"


__all__ = ["EmailLog"]
