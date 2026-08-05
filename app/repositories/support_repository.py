"""Data access for support tickets, complaints and refund requests."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import ClassVar

from sqlalchemy import func, select

from app.common.enums import (
    ComplaintStatus,
    RefundStatus,
    TicketCategory,
    TicketStatus,
)
from app.models.support import Complaint, RefundRequest, SupportTicket
from app.repositories.base import BaseRepository
from app.schemas.pagination import Page, PaginationParams
from app.utils.pagination import apply_pagination

#: Ticket statuses that still need work.
_OPEN_TICKET_STATUSES: tuple[TicketStatus, ...] = (TicketStatus.OPEN, TicketStatus.PENDING)


class SupportTicketRepository(BaseRepository[SupportTicket]):
    """Queries over raised support tickets."""

    model = SupportTicket
    searchable_fields: ClassVar[tuple[str, ...]] = ("ticket_number", "subject", "description")
    sortable_fields: ClassVar[set[str] | None] = {
        "created_at",
        "updated_at",
        "status",
        "priority",
    }
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "ticket_number",
        "category",
        "priority",
        "status",
        "escalated",
        "created_at",
    }

    async def get_for_user(self, ticket_id: uuid.UUID, user_id: uuid.UUID) -> SupportTicket | None:
        """Return a ticket only when it belongs to the given account.

        Args:
            ticket_id: Ticket to load.
            user_id: Account that must own it.

        Returns:
            The ticket, or ``None``.
        """
        result = await self.session.execute(
            select(SupportTicket).where(
                SupportTicket.id == ticket_id, SupportTicket.user_id == user_id
            )
        )
        return result.scalar_one_or_none()

    async def get_by_number(self, ticket_number: str) -> SupportTicket | None:
        """Return the ticket carrying a customer reference.

        Args:
            ticket_number: Reference as quoted by the customer, in any casing.

        Returns:
            The ticket, or ``None``.
        """
        result = await self.session.execute(
            select(SupportTicket).where(
                func.upper(SupportTicket.ticket_number) == ticket_number.strip().upper()
            )
        )
        return result.scalar_one_or_none()

    async def number_exists(self, ticket_number: str) -> bool:
        """Return whether a customer reference is already in use."""
        result = await self.session.execute(
            select(SupportTicket.id).where(SupportTicket.ticket_number == ticket_number).limit(1)
        )
        return result.first() is not None

    async def paginate_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: TicketStatus | None = None,
        category: TicketCategory | None = None,
        term: str | None = None,
    ) -> Page[SupportTicket]:
        """Return a page of an account's tickets, newest first.

        Args:
            user_id: Account whose tickets are listed.
            params: Validated pagination parameters.
            status: Restrict to one lifecycle state.
            category: Restrict to one subject area.
            term: Free-text term matched against reference, subject and body.

        Returns:
            A page of tickets.
        """
        statement = select(SupportTicket).where(SupportTicket.user_id == user_id)
        if status is not None:
            statement = statement.where(SupportTicket.status == status)
        if category is not None:
            statement = statement.where(SupportTicket.category == category)
        if term and term.strip():
            pattern = f"%{_escape_like(term.strip())}%"
            statement = statement.where(
                SupportTicket.subject.ilike(pattern)
                | SupportTicket.description.ilike(pattern)
                | SupportTicket.ticket_number.ilike(pattern)
            )

        total = await self._count_for(statement)
        page = apply_pagination(self._ordered(statement, params), params)
        result = await self.session.execute(page)
        return Page.create(
            result.scalars().all(),
            page=params.page,
            page_size=params.page_size,
            total_items=total,
        )

    async def count_open_for_user(self, user_id: uuid.UUID) -> int:
        """Return how many of an account's tickets still need work."""
        result = await self.session.execute(
            select(func.count(SupportTicket.id)).where(
                SupportTicket.user_id == user_id,
                SupportTicket.status.in_(_OPEN_TICKET_STATUSES),
            )
        )
        return int(result.scalar_one())

    async def count_by_status(self) -> dict[str, int]:
        """Return how many tickets sit in each lifecycle state."""
        result = await self.session.execute(
            select(SupportTicket.status, func.count(SupportTicket.id)).group_by(
                SupportTicket.status
            )
        )
        return {status.value: int(count) for status, count in result.all()}

    async def recent_for_user(
        self, user_id: uuid.UUID, *, limit: int = 5
    ) -> Sequence[SupportTicket]:
        """Return an account's most recent tickets.

        Used to give the assistant the customer's support history before it
        answers, so it does not ask about something already reported.

        Args:
            user_id: Account to inspect.
            limit: Largest number of tickets to return.

        Returns:
            The newest tickets first.
        """
        result = await self.session.execute(
            select(SupportTicket)
            .where(SupportTicket.user_id == user_id)
            .order_by(SupportTicket.created_at.desc())
            .limit(limit)
        )
        return result.scalars().all()


class ComplaintRepository(BaseRepository[Complaint]):
    """Queries over submitted complaints."""

    model = Complaint
    searchable_fields: ClassVar[tuple[str, ...]] = ("description", "resolution")
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "status"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "ticket_id",
        "complaint_type",
        "status",
        "created_at",
    }

    async def get_for_user(self, complaint_id: uuid.UUID, user_id: uuid.UUID) -> Complaint | None:
        """Return a complaint only when it belongs to the given account."""
        result = await self.session.execute(
            select(Complaint).where(Complaint.id == complaint_id, Complaint.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def paginate_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: ComplaintStatus | None = None,
    ) -> Page[Complaint]:
        """Return a page of an account's complaints, newest first.

        Args:
            user_id: Account whose complaints are listed.
            params: Validated pagination parameters.
            status: Restrict to one review state.

        Returns:
            A page of complaints.
        """
        filters: dict[str, object] = {"user_id": user_id}
        if status is not None:
            filters["status"] = status
        return await self.paginate(params, filters=filters)

    async def count_for_ticket(self, ticket_id: uuid.UUID) -> int:
        """Return how many complaints hang off a ticket."""
        return await self.count(filters={"ticket_id": ticket_id})


class RefundRepository(BaseRepository[RefundRequest]):
    """Queries over refund requests."""

    model = RefundRequest
    searchable_fields: ClassVar[tuple[str, ...]] = ("reason", "decision_note")
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "amount", "status"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "ticket_id",
        "status",
        "created_at",
    }

    async def get_for_user(self, refund_id: uuid.UUID, user_id: uuid.UUID) -> RefundRequest | None:
        """Return a refund request only when it belongs to the given account."""
        result = await self.session.execute(
            select(RefundRequest).where(
                RefundRequest.id == refund_id, RefundRequest.user_id == user_id
            )
        )
        return result.scalar_one_or_none()

    async def paginate_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: RefundStatus | None = None,
    ) -> Page[RefundRequest]:
        """Return a page of an account's refund requests, newest first.

        Args:
            user_id: Account whose requests are listed.
            params: Validated pagination parameters.
            status: Restrict to one workflow state.

        Returns:
            A page of refund requests.
        """
        filters: dict[str, object] = {"user_id": user_id}
        if status is not None:
            filters["status"] = status
        return await self.paginate(params, filters=filters)

    async def total_outstanding(self, user_id: uuid.UUID) -> Decimal:
        """Return the value of an account's undecided refund requests.

        Args:
            user_id: Account to total.

        Returns:
            The summed amount, zero when nothing is outstanding.
        """
        result = await self.session.execute(
            select(func.coalesce(func.sum(RefundRequest.amount), 0)).where(
                RefundRequest.user_id == user_id,
                RefundRequest.status.in_(
                    (RefundStatus.PENDING, RefundStatus.APPROVED, RefundStatus.PROCESSING)
                ),
            )
        )
        return Decimal(result.scalar_one())

    async def count_pending(self, user_id: uuid.UUID) -> int:
        """Return how many of an account's requests are still pending."""
        return await self.count(filters={"user_id": user_id, "status": RefundStatus.PENDING})


def _escape_like(value: str) -> str:
    """Escape ``LIKE`` wildcards so user input matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


__all__ = ["ComplaintRepository", "RefundRepository", "SupportTicketRepository"]
