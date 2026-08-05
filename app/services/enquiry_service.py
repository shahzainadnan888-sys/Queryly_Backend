"""Ticket replies and property enquiries.

Two conversations the platform did not previously support: answering a support
ticket, and asking a property's owner a question. Both exist here because both
are "somebody wrote something, tell the other side".

**A property enquiry does not disclose the owner's address to the enquirer,
nor the enquirer's to the owner beyond what they chose to share.** The message
goes out from Queryly with a reply-to of whatever contact the sender supplied,
so neither side learns anything the other did not offer.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select

from app.common.enums import TicketStatus, UserRole
from app.core.config import Settings
from app.core.exceptions import (
    BadRequestError,
    PropertyNotFoundError,
    TicketClosedError,
    TicketNotFoundError,
)
from app.models.property import Property
from app.models.support import SupportTicket
from app.models.ticket_reply import TicketReply
from app.models.user import User
from app.repositories.property_repository import PropertyRepository
from app.repositories.support_repository import SupportTicketRepository
from app.services.base import BaseService


class TicketReplyService(BaseService):
    """Adds and reads the messages on a support ticket."""

    def __init__(
        self,
        *,
        tickets: SupportTicketRepository,
        config: Settings | None = None,
    ) -> None:
        """Bind the ticket repository.

        Args:
            tickets: Repository over tickets.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=tickets.session, config=config)
        self.tickets = tickets

    async def list_replies(self, ticket_id: uuid.UUID, *, reader: User) -> Sequence[TicketReply]:
        """Return a ticket's conversation, oldest first.

        Args:
            ticket_id: Ticket to read.
            reader: Who is reading, which decides whether internal notes are
                included.

        Returns:
            The replies visible to this reader.

        Raises:
            TicketNotFoundError: If the ticket is missing, or belongs to
                somebody else and the reader is not staff.
        """
        await self._reachable(ticket_id, reader)

        statement = select(TicketReply).where(TicketReply.ticket_id == ticket_id)
        if not reader.is_staff:
            # An internal note is written for colleagues. Filtered in the
            # query rather than after it, so a serialisation bug cannot leak
            # one.
            statement = statement.where(TicketReply.is_internal.is_(False))

        statement = statement.order_by(TicketReply.created_at.asc())
        return (await self.session.execute(statement)).scalars().all()

    async def add_reply(
        self,
        ticket_id: uuid.UUID,
        *,
        author: User,
        body: str,
        is_internal: bool = False,
    ) -> tuple[TicketReply, SupportTicket]:
        """Add a message to a ticket.

        Args:
            ticket_id: Ticket to reply on.
            author: Who is writing.
            body: What they wrote.
            is_internal: Whether this is an agent-only note. Only staff may
                set it; a customer asking for one is refused rather than
                silently having it ignored.

        Returns:
            The reply and the ticket it belongs to.

        Raises:
            TicketNotFoundError: If the ticket is unreachable for this author.
            TicketClosedError: If the ticket is already resolved.
            BadRequestError: If a customer asked for an internal note.
        """
        ticket = await self._reachable(ticket_id, author)

        if ticket.status.is_terminal:
            raise TicketClosedError(
                f"This ticket is closed. Raise a new one and reference {ticket.ticket_number}."
            )
        if is_internal and not author.is_staff:
            raise BadRequestError("Only support agents can add internal notes.")

        staff = author.is_staff and author.id != ticket.user_id
        reply = TicketReply(
            ticket_id=ticket.id,
            author_id=author.id,
            body=body,
            is_staff_reply=staff,
            is_internal=is_internal,
        )
        self.session.add(reply)

        # A staff reply moves the ticket to "pending" — waiting on the
        # customer. A customer reply reopens it, because they have said
        # something nobody has answered.
        if staff and not is_internal:
            ticket.status = TicketStatus.PENDING
        elif not staff:
            ticket.status = TicketStatus.OPEN

        await self.session.flush()
        await self.session.refresh(reply)

        self.log.info(
            "Reply added to ticket {} by {}",
            ticket.ticket_number,
            "staff" if staff else "customer",
        )
        return reply, ticket

    async def _reachable(self, ticket_id: uuid.UUID, reader: User) -> SupportTicket:
        """Return a ticket this reader may see.

        Staff may reach any ticket; everyone else only their own.

        Raises:
            TicketNotFoundError: If it is missing or not theirs.
        """
        if reader.role is UserRole.ADMIN or reader.is_staff:
            ticket = await self.tickets.get(ticket_id)
        else:
            ticket = await self.tickets.get_for_user(ticket_id, reader.id)

        if ticket is None:
            raise TicketNotFoundError()
        return ticket


class PropertyEnquiryService(BaseService):
    """Passes a question about a listing to whoever is selling it."""

    def __init__(
        self,
        *,
        properties: PropertyRepository,
        config: Settings | None = None,
    ) -> None:
        """Bind the catalogue repository.

        Args:
            properties: Repository over listings.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=properties.session, config=config)
        self.properties = properties

    async def prepare(self, property_id: uuid.UUID) -> tuple[Property, str]:
        """Return a listing and the address its enquiries go to.

        Args:
            property_id: Listing being asked about.

        Returns:
            The listing and the destination address.

        Raises:
            PropertyNotFoundError: If the listing does not exist.
            BadRequestError: If nobody can be reached about it.
        """
        listing = await self.properties.get(property_id)
        if listing is None:
            raise PropertyNotFoundError()

        destination = self._destination(listing)
        if not destination:
            raise BadRequestError(
                "This listing has no contact on file. Raise a support ticket "
                "and an agent will follow it up."
            )
        return listing, destination

    def _destination(self, listing: Property) -> str | None:
        """Return where an enquiry about a listing should go.

        The seeded catalogue records a name and a phone number but no address,
        so enquiries fall back to the agency's own support inbox — which is
        also the right behaviour for a real feed, where an owner may have
        opted out of direct contact.

        Args:
            listing: The listing being asked about.

        Returns:
            The destination address, or ``None`` when there is none.
        """
        return self.settings.SUPPORT_EMAIL or None


__all__ = ["PropertyEnquiryService", "TicketReplyService"]
