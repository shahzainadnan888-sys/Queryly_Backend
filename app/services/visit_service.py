"""Booking, moving and cancelling property viewings."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta

from app.common.enums import VisitStatus
from app.core.config import Settings
from app.core.constants import (
    VISIT_MAX_ADVANCE_DAYS,
    VISIT_MIN_LEAD_HOURS,
)
from app.core.exceptions import (
    InvalidVisitSlotError,
    PropertyNotFoundError,
    PropertyUnavailableError,
    VisitAlreadyBookedError,
    VisitNotFoundError,
)
from app.data.company import company_profile
from app.models.property import Property
from app.models.visit import PropertyVisit
from app.repositories.property_repository import PropertyRepository
from app.repositories.visit_repository import VisitRepository
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService
from app.utils.datetime_utils import utc_now


class VisitService(BaseService):
    """The rules around when a viewing may be booked, and by whom.

    Scheduling is mocked in the sense that no agent's calendar is consulted,
    but the rules a real calendar would impose are enforced here: viewings
    happen inside opening hours, need notice, cannot be booked years out, and
    one customer holds one open viewing per property.
    """

    def __init__(
        self,
        visits: VisitRepository,
        properties: PropertyRepository,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the repositories this service reads and writes through.

        Args:
            visits: Viewing repository.
            properties: Catalogue repository, used to confirm the listing.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=visits.session, config=config)
        self.visits = visits
        self.properties = properties

    async def schedule(
        self,
        *,
        user_id: uuid.UUID,
        property_id: uuid.UUID,
        visit_date: date,
        visit_time: time,
        notes: str | None = None,
    ) -> PropertyVisit:
        """Book a viewing.

        Args:
            user_id: Account booking the viewing.
            property_id: Property to view.
            visit_date: Local date requested.
            visit_time: Local start time requested.
            notes: Anything to pass on to the agent.

        Returns:
            The booked viewing, with its listing loaded.

        Raises:
            PropertyNotFoundError: If the listing does not exist.
            PropertyUnavailableError: If the listing is off the market.
            InvalidVisitSlotError: If the slot is outside the bookable window.
            VisitAlreadyBookedError: If the account already holds an open
                viewing for this property.
        """
        listing = await self._available_property(property_id)
        self._validate_slot(visit_date, visit_time)

        existing = await self.visits.find_open_booking(user_id=user_id, property_id=property_id)
        if existing is not None:
            raise VisitAlreadyBookedError(
                "You already have a visit booked for this property. "
                "Reschedule it instead of booking a second one.",
                details={"visit_id": str(existing.id)},
            )

        visit = await self.visits.create(
            user_id=user_id,
            property_id=property_id,
            visit_date=visit_date,
            visit_time=visit_time,
            notes=notes,
            status=VisitStatus.SCHEDULED,
        )
        self.log.info(
            "Visit {} booked for property {} on {} {}",
            visit.id,
            listing.id,
            visit_date,
            visit_time,
        )
        return await self._reload(visit.id, user_id)

    async def reschedule(
        self,
        *,
        visit_id: uuid.UUID,
        user_id: uuid.UUID,
        visit_date: date,
        visit_time: time,
        notes: str | None = None,
    ) -> PropertyVisit:
        """Move a viewing to a new slot.

        Args:
            visit_id: Viewing to move.
            user_id: Account that must own it.
            visit_date: New local date.
            visit_time: New local start time.
            notes: Replacement notes, when supplied.

        Returns:
            The updated viewing.

        Raises:
            VisitNotFoundError: If the viewing is missing or owned by someone else.
            InvalidVisitSlotError: If the viewing is already finished or
                cancelled, or the new slot is outside the bookable window.
        """
        visit = await self._owned(visit_id, user_id)
        if not visit.is_open:
            raise InvalidVisitSlotError(
                f"A visit that is already {visit.status.value} cannot be rescheduled."
            )

        self._validate_slot(visit_date, visit_time)
        visit.reschedule(visit_date=visit_date, visit_time=visit_time)
        if notes is not None:
            visit.notes = notes
        await self.session.flush()
        self.log.info("Visit {} moved to {} {}", visit_id, visit_date, visit_time)
        return await self._reload(visit_id, user_id)

    async def cancel(
        self, *, visit_id: uuid.UUID, user_id: uuid.UUID, reason: str | None = None
    ) -> PropertyVisit:
        """Cancel a viewing.

        Args:
            visit_id: Viewing to cancel.
            user_id: Account that must own it.
            reason: Why it is being cancelled.

        Returns:
            The cancelled viewing.

        Raises:
            VisitNotFoundError: If the viewing is missing or owned by someone else.
        """
        visit = await self._owned(visit_id, user_id)
        if visit.status is VisitStatus.CANCELLED:
            # Cancelling twice is not an error — the caller wanted it cancelled
            # and it is. Re-stamping the reason would only lose the first one.
            return visit

        visit.cancel(reason)
        await self.session.flush()
        self.log.info("Visit {} cancelled", visit_id)
        return await self._reload(visit_id, user_id)

    async def get(self, visit_id: uuid.UUID, user_id: uuid.UUID) -> PropertyVisit:
        """Return one of the account's viewings.

        Args:
            visit_id: Viewing to read.
            user_id: Account that must own it.

        Returns:
            The viewing, with its listing loaded.

        Raises:
            VisitNotFoundError: If the viewing is missing or owned by someone else.
        """
        return await self._owned(visit_id, user_id)

    async def list_for_user(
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
            A page of viewings.
        """
        return await self.visits.paginate_for_user(
            user_id, params, status=status, upcoming_only=upcoming_only
        )

    async def upcoming(self, user_id: uuid.UUID, *, limit: int = 5) -> Sequence[PropertyVisit]:
        """Return an account's next viewings, soonest first.

        Args:
            user_id: Account to inspect.
            limit: Largest number of viewings to return.

        Returns:
            The upcoming viewings.
        """
        return await self.visits.list_upcoming(user_id, limit=limit)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _available_property(self, property_id: uuid.UUID) -> Property:
        """Return a listing, refusing one that is off the market.

        Raises:
            PropertyNotFoundError: If the listing does not exist.
            PropertyUnavailableError: If it is reserved, sold or let.
        """
        listing = await self.properties.get(property_id)
        if listing is None:
            raise PropertyNotFoundError()
        if not listing.is_available:
            raise PropertyUnavailableError(
                f"This property is {listing.status.value.replace('_', ' ')} "
                "and is no longer open for viewings."
            )
        return listing

    async def _owned(self, visit_id: uuid.UUID, user_id: uuid.UUID) -> PropertyVisit:
        """Return a viewing owned by the account, or fail.

        Raises:
            VisitNotFoundError: If the viewing is missing or owned by someone else.
        """
        visit = await self.visits.get_for_user(visit_id, user_id)
        if visit is None:
            raise VisitNotFoundError()
        return visit

    async def _reload(self, visit_id: uuid.UUID, user_id: uuid.UUID) -> PropertyVisit:
        """Re-read a viewing with its listing eagerly loaded.

        The relationship is ``lazy="raise"``, so a viewing built by ``create``
        cannot have its listing touched during serialisation. Re-reading is one
        extra query on a write path and removes a whole class of surprise.
        """
        return await self._owned(visit_id, user_id)

    def _validate_slot(self, visit_date: date, visit_time: time) -> None:
        """Reject a slot outside the bookable window.

        Args:
            visit_date: Requested local date.
            visit_time: Requested local start time.

        Raises:
            InvalidVisitSlotError: If the slot is too soon, too far out, or
                outside viewing hours.
        """
        profile = company_profile()
        opens = time.fromisoformat(profile.visit_hours[0])
        closes = time.fromisoformat(profile.visit_hours[1])

        if not opens <= visit_time <= closes:
            raise InvalidVisitSlotError(
                f"Visits run between {profile.visit_hours[0]} and {profile.visit_hours[1]}.",
                details={"opens": profile.visit_hours[0], "closes": profile.visit_hours[1]},
            )

        now = utc_now()
        requested = datetime.combine(visit_date, visit_time, tzinfo=now.tzinfo)

        if requested < now + timedelta(hours=VISIT_MIN_LEAD_HOURS):
            raise InvalidVisitSlotError(
                f"Visits need at least {VISIT_MIN_LEAD_HOURS} hours' notice.",
                details={"minimum_lead_hours": VISIT_MIN_LEAD_HOURS},
            )

        if visit_date > (now.date() + timedelta(days=VISIT_MAX_ADVANCE_DAYS)):
            raise InvalidVisitSlotError(
                f"Visits can be booked up to {VISIT_MAX_ADVANCE_DAYS} days ahead.",
                details={"maximum_advance_days": VISIT_MAX_ADVANCE_DAYS},
            )


__all__ = ["VisitService"]
