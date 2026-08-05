"""Support tickets, complaints, refunds and escalation to a human agent.

Four aggregates sit in one module because they are one workflow: a complaint or
a refund request is always *attached* to a ticket, and escalation is a
transition on one. Splitting them would mean three services all reaching into
the ticket repository and three chances for the reference number to be minted
inconsistently.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from app.common.enums import (
    ComplaintStatus,
    ComplaintType,
    RefundStatus,
    TicketCategory,
    TicketPriority,
    TicketStatus,
)
from app.core.config import Settings
from app.core.constants import (
    DEFAULT_CURRENCY,
    ESCALATION_WAIT_MINUTES,
    TICKET_NUMBER_HEX_BYTES,
    TICKET_NUMBER_MAX_ATTEMPTS,
    TICKET_NUMBER_PREFIX,
)
from app.core.exceptions import (
    ComplaintNotFoundError,
    ConflictError,
    RefundNotFoundError,
    TicketClosedError,
    TicketNotFoundError,
)
from app.core.security import generate_hex_token
from app.models.support import Complaint, RefundRequest, SupportTicket
from app.repositories.support_repository import (
    ComplaintRepository,
    RefundRepository,
    SupportTicketRepository,
)
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService

#: Categories that raise a ticket at a higher priority than the default.
#: A payment or refund problem costs the customer money while it waits.
_ELEVATED_CATEGORIES: frozenset[TicketCategory] = frozenset(
    {TicketCategory.PAYMENT_ISSUE, TicketCategory.REFUND}
)


@dataclass(frozen=True, slots=True)
class Escalation:
    """The outcome of handing a ticket to a human agent."""

    ticket: SupportTicket
    reference: str
    estimated_wait_minutes: int
    message: str


class SupportTicketService(BaseService):
    """Raising and reading support tickets."""

    def __init__(
        self,
        tickets: SupportTicketRepository,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the ticket repository.

        Args:
            tickets: Ticket repository.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=tickets.session, config=config)
        self.tickets = tickets

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        category: TicketCategory,
        subject: str,
        description: str,
        priority: TicketPriority | None = None,
    ) -> SupportTicket:
        """Raise a ticket.

        Args:
            user_id: Account raising it.
            category: Subject area.
            subject: One-line summary.
            description: Full description of the problem.
            priority: Explicit priority. Defaults to one derived from the
                category, so a payment problem is not left at normal because
                the caller did not think to raise it.

        Returns:
            The raised ticket.
        """
        ticket = await self.tickets.create(
            user_id=user_id,
            ticket_number=await self._next_number(),
            category=category,
            priority=priority or self._default_priority(category),
            status=TicketStatus.OPEN,
            subject=subject,
            description=description,
        )
        self.log.info("Ticket {} raised for account {}", ticket.ticket_number, user_id)
        return ticket

    async def get(self, ticket_id: uuid.UUID, user_id: uuid.UUID) -> SupportTicket:
        """Return one of the account's tickets.

        Args:
            ticket_id: Ticket to read.
            user_id: Account that must own it.

        Returns:
            The ticket.

        Raises:
            TicketNotFoundError: If it is missing or owned by someone else.
        """
        ticket = await self.tickets.get_for_user(ticket_id, user_id)
        if ticket is None:
            raise TicketNotFoundError()
        return ticket

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: TicketStatus | None = None,
        category: TicketCategory | None = None,
        term: str | None = None,
    ) -> Page[SupportTicket]:
        """Return a page of an account's tickets.

        Args:
            user_id: Account whose tickets are listed.
            params: Validated pagination parameters.
            status: Restrict to one lifecycle state.
            category: Restrict to one subject area.
            term: Free-text term.

        Returns:
            A page of tickets.
        """
        return await self.tickets.paginate_for_user(
            user_id, params, status=status, category=category, term=term
        )

    async def escalate(
        self, *, ticket_id: uuid.UUID, user_id: uuid.UUID, reason: str | None = None
    ) -> Escalation:
        """Hand a ticket to a human agent.

        Mocked in that no agent is actually paged, but the state change is
        real: the ticket is marked escalated and raised in priority, so it
        surfaces at the top of a queue when one exists.

        Args:
            ticket_id: Ticket to escalate.
            user_id: Account that must own it.
            reason: Why the assistant could not resolve it.

        Returns:
            The escalation, with a reference and an expected wait.

        Raises:
            TicketNotFoundError: If the ticket is missing or owned by someone else.
            TicketClosedError: If the ticket has already been resolved.
        """
        ticket = await self.get(ticket_id, user_id)
        if ticket.status.is_terminal:
            raise TicketClosedError(
                "This ticket is already closed. Raise a new one and it will be "
                "linked to the original."
            )

        ticket.escalated = True
        ticket.status = TicketStatus.PENDING
        if ticket.priority in (TicketPriority.LOW, TicketPriority.NORMAL):
            ticket.priority = TicketPriority.HIGH
        if reason:
            ticket.description = f"{ticket.description}\n\n---\nEscalated: {reason}"
        await self.session.flush()

        self.log.info("Ticket {} escalated to a human agent", ticket.ticket_number)
        return Escalation(
            ticket=ticket,
            reference=ticket.ticket_number,
            estimated_wait_minutes=ESCALATION_WAIT_MINUTES,
            message=(
                f"I have passed this to a human agent. Your reference is "
                f"**{ticket.ticket_number}** and someone will be with you in "
                f"about {ESCALATION_WAIT_MINUTES} minutes during office hours."
            ),
        )

    async def resolve(
        self,
        *,
        ticket_id: uuid.UUID,
        user_id: uuid.UUID,
        status: TicketStatus = TicketStatus.RESOLVED,
    ) -> SupportTicket:
        """Close a ticket.

        Args:
            ticket_id: Ticket to close.
            user_id: Account that must own it.
            status: Terminal status to record.

        Returns:
            The closed ticket.

        Raises:
            TicketNotFoundError: If the ticket is missing or owned by someone else.
        """
        ticket = await self.get(ticket_id, user_id)
        ticket.resolve(status=status)
        await self.session.flush()
        return ticket

    @staticmethod
    def _default_priority(category: TicketCategory) -> TicketPriority:
        """Return the priority a category is raised at by default."""
        return TicketPriority.HIGH if category in _ELEVATED_CATEGORIES else TicketPriority.NORMAL

    async def _next_number(self) -> str:
        """Return an unused customer reference.

        Retried rather than assumed unique: the reference is short by design so
        it can be read over a phone, which leaves enough collision probability
        to be worth a check. The unique index is still the real guarantee — this
        just keeps the common case from ever reaching it.

        Returns:
            A reference such as ``QRY-8F3A21``.

        Raises:
            ConflictError: If several independent draws all collided, which
                means something is wrong with the entropy source rather than
                with this request.
        """
        for _ in range(TICKET_NUMBER_MAX_ATTEMPTS):
            candidate = (
                f"{TICKET_NUMBER_PREFIX}-{generate_hex_token(TICKET_NUMBER_HEX_BYTES).upper()}"
            )
            if not await self.tickets.number_exists(candidate):
                return candidate

        raise ConflictError("Could not allocate a ticket reference. Please try again.")


class ComplaintService(BaseService):
    """Recording complaints against the service."""

    def __init__(
        self,
        complaints: ComplaintRepository,
        tickets: SupportTicketService,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the complaint repository and the ticket service.

        Args:
            complaints: Complaint repository.
            tickets: Service used to raise the tracking ticket.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=complaints.session, config=config)
        self.complaints = complaints
        self.tickets = tickets

    async def submit(
        self,
        *,
        user_id: uuid.UUID,
        complaint_type: ComplaintType,
        description: str,
        subject: str | None = None,
        ticket_id: uuid.UUID | None = None,
    ) -> Complaint:
        """Record a complaint, raising a ticket to track it.

        Args:
            user_id: Account submitting it.
            complaint_type: What the complaint is about.
            description: The complaint in the customer's words.
            subject: Optional summary; derived from the type when absent.
            ticket_id: Attach to an existing ticket instead of raising one.

        Returns:
            The recorded complaint.

        Raises:
            TicketNotFoundError: If ``ticket_id`` names a ticket the account
                does not own.
        """
        if ticket_id is not None:
            ticket = await self.tickets.get(ticket_id, user_id)
        else:
            readable = complaint_type.value.replace("_", " ")
            ticket = await self.tickets.create(
                user_id=user_id,
                category=TicketCategory.COMPLAINT,
                subject=subject or f"Complaint: {readable}",
                description=description,
            )

        complaint = await self.complaints.create(
            user_id=user_id,
            ticket_id=ticket.id,
            complaint_type=complaint_type,
            description=description,
            status=ComplaintStatus.SUBMITTED,
        )
        self.log.info("Complaint {} recorded under ticket {}", complaint.id, ticket.ticket_number)
        return complaint

    async def get(self, complaint_id: uuid.UUID, user_id: uuid.UUID) -> Complaint:
        """Return one of the account's complaints.

        Raises:
            ComplaintNotFoundError: If it is missing or owned by someone else.
        """
        complaint = await self.complaints.get_for_user(complaint_id, user_id)
        if complaint is None:
            raise ComplaintNotFoundError()
        return complaint

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: ComplaintStatus | None = None,
    ) -> Page[Complaint]:
        """Return a page of an account's complaints."""
        return await self.complaints.paginate_for_user(user_id, params, status=status)


class RefundService(BaseService):
    """The refund workflow, from request to decision."""

    def __init__(
        self,
        refunds: RefundRepository,
        tickets: SupportTicketService,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the refund repository and the ticket service.

        Args:
            refunds: Refund repository.
            tickets: Service used to raise the tracking ticket.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=refunds.session, config=config)
        self.refunds = refunds
        self.tickets = tickets

    async def request(
        self,
        *,
        user_id: uuid.UUID,
        amount: Decimal,
        reason: str,
        currency: str = DEFAULT_CURRENCY,
        ticket_id: uuid.UUID | None = None,
    ) -> RefundRequest:
        """Open a refund request, raising a ticket to track it.

        Args:
            user_id: Account requesting the refund.
            amount: Amount asked for.
            reason: Why it is being asked for.
            currency: ISO 4217 code the amount is quoted in.
            ticket_id: Attach to an existing ticket instead of raising one.

        Returns:
            The opened request.

        Raises:
            TicketNotFoundError: If ``ticket_id`` names a ticket the account
                does not own.
        """
        if ticket_id is not None:
            ticket = await self.tickets.get(ticket_id, user_id)
        else:
            ticket = await self.tickets.create(
                user_id=user_id,
                category=TicketCategory.REFUND,
                subject=f"Refund request: {currency} {amount:,.2f}",
                description=reason,
            )

        refund = await self.refunds.create(
            user_id=user_id,
            ticket_id=ticket.id,
            amount=amount,
            currency=currency,
            reason=reason,
            status=RefundStatus.PENDING,
        )
        self.log.info(
            "Refund {} for {} {} opened under ticket {}",
            refund.id,
            currency,
            amount,
            ticket.ticket_number,
        )
        return refund

    async def get(self, refund_id: uuid.UUID, user_id: uuid.UUID) -> RefundRequest:
        """Return one of the account's refund requests.

        Raises:
            RefundNotFoundError: If it is missing or owned by someone else.
        """
        refund = await self.refunds.get_for_user(refund_id, user_id)
        if refund is None:
            raise RefundNotFoundError()
        return refund

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: RefundStatus | None = None,
    ) -> Page[RefundRequest]:
        """Return a page of an account's refund requests."""
        return await self.refunds.paginate_for_user(user_id, params, status=status)

    async def decide(
        self,
        *,
        refund_id: uuid.UUID,
        user_id: uuid.UUID,
        status: RefundStatus,
        note: str | None = None,
    ) -> RefundRequest:
        """Record a decision on a refund request.

        Args:
            refund_id: Request to decide.
            user_id: Account that owns it.
            status: New status.
            note: Explanation of the decision.

        Returns:
            The updated request.

        Raises:
            RefundNotFoundError: If it is missing or owned by someone else.
            ConflictError: If the request has already been settled.
        """
        refund = await self.get(refund_id, user_id)
        if refund.status.is_terminal:
            raise ConflictError(
                f"This refund is already {refund.status.value} and cannot be changed."
            )
        refund.decide(status, note=note)
        await self.session.flush()
        self.log.info("Refund {} moved to {}", refund_id, status.value)
        return refund

    async def summary(self, user_id: uuid.UUID) -> dict[str, object]:
        """Return an account's refund position.

        Args:
            user_id: Account to summarise.

        Returns:
            The number of pending requests and the outstanding value.
        """
        return {
            "pending": await self.refunds.count_pending(user_id),
            "outstanding_amount": await self.refunds.total_outstanding(user_id),
            "currency": DEFAULT_CURRENCY,
        }


__all__ = [
    "ComplaintService",
    "Escalation",
    "RefundService",
    "SupportTicketService",
]
