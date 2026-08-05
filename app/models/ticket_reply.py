"""Replies on a support ticket.

A ticket was previously a single description with no way to answer it. This
turns it into a conversation: the customer adds context, an agent responds, and
each side is emailed when the other writes.

``is_staff_reply`` is stored rather than derived from the author's current role,
because a role can change. Someone who answers a ticket as an agent and later
becomes an ordinary user still wrote that reply as staff, and a transcript that
silently reclassified itself when their role changed would be misleading.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Index, Text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.support import SupportTicket
    from app.models.user import User


class TicketReply(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """One message on a support ticket, from either side."""

    __tablename__ = "ticket_replies"

    ticket_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("support_tickets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Ticket this reply belongs to.",
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
        index=True,
        doc="Account that wrote it; ``NULL`` once that account is closed.",
    )
    body: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="What was written.",
    )
    is_staff_reply: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether an agent wrote it, as judged when it was written.",
    )
    is_internal: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc=(
            "An agent-only note. Never returned to the customer and never "
            "emailed — the endpoint filters these out for a non-staff reader."
        ),
    )

    ticket: Mapped[SupportTicket] = relationship(back_populates="replies", lazy="raise")
    author: Mapped[User | None] = relationship(lazy="raise")

    __table_args__ = (
        # A transcript is read oldest-first for one ticket, which is the only
        # way this table is ever queried.
        Index("ix_ticket_replies_ticket_created", "ticket_id", "created_at"),
    )

    def __repr__(self) -> str:
        """Return a debug representation including who wrote it."""
        side = "staff" if self.is_staff_reply else "customer"
        return f"<TicketReply ticket_id={self.ticket_id!r} by={side}>"


__all__ = ["TicketReply"]
