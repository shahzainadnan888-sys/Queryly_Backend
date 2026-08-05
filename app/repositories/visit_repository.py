"""Data access for scheduled property viewings."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from typing import ClassVar

from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.common.enums import VisitStatus
from app.models.visit import PropertyVisit
from app.repositories.base import BaseRepository
from app.schemas.pagination import Page, PaginationParams
from app.utils.datetime_utils import utc_today
from app.utils.pagination import apply_pagination

#: Statuses that still hold a slot in the calendar.
_OPEN_STATUSES: tuple[VisitStatus, ...] = (
    VisitStatus.SCHEDULED,
    VisitStatus.CONFIRMED,
    VisitStatus.RESCHEDULED,
)


class VisitRepository(BaseRepository[PropertyVisit]):
    """Queries over booked viewings.

    Reads that render a visit to a caller eager-load the listing: a viewing is
    meaningless without the property it is for, and the relationship is
    ``lazy="raise"``, so a forgotten join fails loudly here rather than issuing
    one query per row at serialisation time.
    """

    model = PropertyVisit
    sortable_fields: ClassVar[set[str] | None] = {
        "created_at",
        "visit_date",
        "status",
    }
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "property_id",
        "status",
        "visit_date",
    }
    default_order_by: ClassVar[str] = "visit_date"
    default_order_desc: ClassVar[bool] = False

    async def get_for_user(self, visit_id: uuid.UUID, user_id: uuid.UUID) -> PropertyVisit | None:
        """Return a viewing only when it belongs to the given account.

        Ownership is part of the query rather than a check afterwards, so a
        caller cannot forget it and read someone else's booking.

        Args:
            visit_id: Viewing to load.
            user_id: Account that must own it.

        Returns:
            The viewing with its listing loaded, or ``None``.
        """
        result = await self.session.execute(
            select(PropertyVisit)
            .options(joinedload(PropertyVisit.listing))
            .where(PropertyVisit.id == visit_id, PropertyVisit.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def paginate_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: VisitStatus | None = None,
        upcoming_only: bool = False,
    ) -> Page[PropertyVisit]:
        """Return a page of an account's viewings.

        Args:
            user_id: Account whose viewings are listed.
            params: Validated pagination parameters.
            status: Restrict to one lifecycle state.
            upcoming_only: Keep only open viewings dated today or later.

        Returns:
            A page of viewings, each with its listing loaded.
        """
        statement = select(PropertyVisit).where(PropertyVisit.user_id == user_id)
        if status is not None:
            statement = statement.where(PropertyVisit.status == status)
        if upcoming_only:
            statement = statement.where(
                PropertyVisit.visit_date >= utc_today(),
                PropertyVisit.status.in_(_OPEN_STATUSES),
            )

        total = await self._count_for(statement)
        page = apply_pagination(self._ordered(statement, params), params)
        result = await self.session.execute(page.options(joinedload(PropertyVisit.listing)))
        return Page.create(
            result.scalars().all(),
            page=params.page,
            page_size=params.page_size,
            total_items=total,
        )

    async def find_open_booking(
        self, *, user_id: uuid.UUID, property_id: uuid.UUID
    ) -> PropertyVisit | None:
        """Return the account's outstanding viewing for a property, if any.

        Backs the duplicate-booking rule: a customer may hold one open viewing
        per property, and asking for a second should reschedule the first
        rather than quietly create a rival booking.

        Args:
            user_id: Account to check.
            property_id: Property to check.

        Returns:
            The open viewing, or ``None``.
        """
        result = await self.session.execute(
            select(PropertyVisit)
            .where(
                PropertyVisit.user_id == user_id,
                PropertyVisit.property_id == property_id,
                PropertyVisit.status.in_(_OPEN_STATUSES),
            )
            .order_by(PropertyVisit.visit_date.asc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_upcoming(
        self, user_id: uuid.UUID, *, limit: int = 10
    ) -> Sequence[PropertyVisit]:
        """Return an account's next viewings, soonest first.

        Args:
            user_id: Account to inspect.
            limit: Largest number of viewings to return.

        Returns:
            The upcoming viewings, each with its listing loaded.
        """
        result = await self.session.execute(
            select(PropertyVisit)
            .options(joinedload(PropertyVisit.listing))
            .where(
                PropertyVisit.user_id == user_id,
                PropertyVisit.visit_date >= utc_today(),
                PropertyVisit.status.in_(_OPEN_STATUSES),
            )
            .order_by(PropertyVisit.visit_date.asc(), PropertyVisit.visit_time.asc())
            .limit(limit)
        )
        return result.scalars().all()

    async def count_on_date(self, *, property_id: uuid.UUID, visit_date: date) -> int:
        """Return how many open viewings a property already has on a date.

        Args:
            property_id: Property to check.
            visit_date: Local date to check.

        Returns:
            The number of open bookings.
        """
        result = await self.session.execute(
            select(func.count(PropertyVisit.id)).where(
                PropertyVisit.property_id == property_id,
                PropertyVisit.visit_date == visit_date,
                PropertyVisit.status.in_(_OPEN_STATUSES),
            )
        )
        return int(result.scalar_one())

    async def count_for_user(self, user_id: uuid.UUID, *, open_only: bool = False) -> int:
        """Return how many viewings an account holds.

        Args:
            user_id: Account to count for.
            open_only: Whether to count only viewings still expected to happen.

        Returns:
            The number of viewings.
        """
        statement = select(func.count(PropertyVisit.id)).where(PropertyVisit.user_id == user_id)
        if open_only:
            statement = statement.where(PropertyVisit.status.in_(_OPEN_STATUSES))
        return int((await self.session.execute(statement)).scalar_one())


__all__ = ["VisitRepository"]
