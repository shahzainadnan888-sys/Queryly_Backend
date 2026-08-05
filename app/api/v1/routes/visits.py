"""Booking, moving and cancelling property viewings."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Path, Query, status

from app.common.enums import (
    ActivityType,
    EmailType,
    ListingType,
    NotificationType,
    VisitStatus,
)
from app.core.constants import Tags
from app.core.dependencies import (
    ActiveUserDep,
    ActivityServiceDep,
    NotificationServiceDep,
    PaginationDep,
    PropertyRepositoryDep,
    VisitServiceDep,
)
from app.models.property import Property
from app.models.visit import PropertyVisit
from app.schemas.property import (
    PropertySummary,
    VisitCancel,
    VisitCreate,
    VisitResponse,
    VisitUpdate,
)
from app.schemas.response import APIResponse, ResponseSpec, error_responses
from app.services.email_dispatcher import Recipient
from app.services.email_dispatcher import queue as queue_email
from app.utils.response import paginated_response, success_response

router = APIRouter(prefix="/visits", tags=[Tags.VISITS.value])

_AUTH: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED)
_BOOKING_ERRORS: ResponseSpec = error_responses(
    status.HTTP_401_UNAUTHORIZED,
    status.HTTP_404_NOT_FOUND,
    status.HTTP_409_CONFLICT,
    status.HTTP_422_UNPROCESSABLE_CONTENT,
)
_NOT_FOUND: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND)

VisitIdPath = Annotated[uuid.UUID, Path(description="Visit identifier.")]


def booking_reference(visit: PropertyVisit) -> str:
    """Return the short reference a customer quotes for a viewing.

    Derived from the identifier rather than stored, so there is no counter to
    keep and no second column that can drift out of step with the row it
    labels. Uppercase hex only — a reference is read down a phone line, and
    mixed case does not survive that.

    Args:
        visit: The viewing.

    Returns:
        A reference such as ``VIS-8F3A21``.
    """
    return f"VIS-{visit.id.hex[:6].upper()}"


def _slot(visit: PropertyVisit) -> tuple[str, str]:
    """Return a viewing's date and time, formatted for a person."""
    return visit.visit_date.strftime("%A, %d %B %Y"), visit.visit_time.strftime("%H:%M")


def _address(listing: Property) -> str:
    """Return a listing's address as one line."""
    return ", ".join(part for part in (listing.address, listing.area, listing.city) if part)


def _price(listing: Property) -> str:
    """Return a listing's price with its currency and rental period."""
    suffix = "/month" if listing.listing_type is ListingType.RENT else ""
    return f"{listing.currency} {listing.price:,.0f}{suffix}"


def _status_label(status: VisitStatus) -> str:
    """Return a viewing status as a phrase rather than an identifier."""
    return status.value.replace("_", " ").title()


def _to_response(visit: PropertyVisit) -> VisitResponse:
    """Render a viewing, including its listing when one was loaded.

    The listing is read through the instance dictionary rather than the
    attribute: the relationship is ``lazy="raise"``, so touching it on a
    viewing that was not loaded with a join would raise instead of returning
    ``None``.

    Args:
        visit: The viewing to render.

    Returns:
        The response payload.
    """
    listing = visit.__dict__.get("listing")
    return VisitResponse(
        id=visit.id,
        created_at=visit.created_at,
        updated_at=visit.updated_at,
        property_id=visit.property_id,
        property=PropertySummary.model_validate(listing) if listing is not None else None,
        visit_date=visit.visit_date,
        visit_time=visit.visit_time,
        status=visit.status,
        notes=visit.notes,
        cancellation_reason=visit.cancellation_reason,
        cancelled_at=visit.cancelled_at,
    )


@router.post(
    "",
    response_model=APIResponse[VisitResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Book a visit",
    description=(
        "Books a viewing of a property for the signed-in user.\n\n"
        "**Rules enforced:**\n\n"
        "- The property must still be available; a sold or let listing is "
        "rejected with a 409.\n"
        "- The slot must fall between 10:00 and 18:00, any day of the week.\n"
        "- At least two hours' notice, and no more than 90 days ahead.\n"
        "- One open viewing per property per customer. Asking for a second "
        "returns a 409 carrying the existing `visit_id` in "
        "`meta.error.details` — reschedule that one instead."
    ),
    responses=_BOOKING_ERRORS,
)
async def book_visit(
    payload: VisitCreate,
    user: ActiveUserDep,
    visits: VisitServiceDep,
    properties: PropertyRepositoryDep,
    notifications: NotificationServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
) -> APIResponse[VisitResponse]:
    """Book a viewing for the caller."""
    visit = await visits.schedule(
        user_id=user.id,
        property_id=payload.property_id,
        visit_date=payload.visit_date,
        visit_time=payload.visit_time,
        notes=payload.notes,
    )
    background.add_task(
        notifications.notify,
        user_id=user.id,
        type=NotificationType.PROPERTY_VISIT_SCHEDULED,
        title="Visit booked",
        message=f"Your viewing is confirmed for {visit.visit_date} at {visit.visit_time}.",
        action_url=f"/visits/{visit.id}",
        metadata={"visit_id": str(visit.id), "property_id": str(visit.property_id)},
    )
    background.add_task(
        activity.record,
        user_id=user.id,
        activity_type=ActivityType.VISIT_SCHEDULED,
        title="Booked a property visit",
        metadata={"visit_id": str(visit.id), "property_id": str(visit.property_id)},
    )

    listing = await properties.get(visit.property_id)
    if listing is not None:
        visit_date, visit_time = _slot(visit)
        queue_email(
            background,
            EmailType.BOOKING_CONFIRMATION,
            Recipient(email=user.email, name=user.first_name, user_id=user.id),
            booking_reference=booking_reference(visit),
            booking_id=visit.id,
            property_title=listing.title,
            property_address=_address(listing),
            price=_price(listing),
            visit_date=visit_date,
            visit_time=visit_time,
            status=_status_label(visit.status),
            owner_name=listing.owner_name,
            owner_phone=listing.owner_phone,
            latitude=listing.latitude,
            longitude=listing.longitude,
        )

    return success_response(_to_response(visit), message="Visit booked.")


@router.get(
    "",
    response_model=APIResponse[list[VisitResponse]],
    summary="List my visits",
    description=(
        "Returns the signed-in user's viewings, soonest first, with pagination "
        "metadata in `meta.pagination`. Each entry carries a summary of the "
        "property, so a list can be rendered without a second call.\n\n"
        "Pass `upcoming=true` for only the viewings still ahead, or `status` "
        "to filter on one lifecycle state."
    ),
    responses=_AUTH,
)
async def list_visits(
    user: ActiveUserDep,
    visits: VisitServiceDep,
    pagination: PaginationDep,
    status_filter: Annotated[
        VisitStatus | None, Query(alias="status", description="Lifecycle state.")
    ] = None,
    upcoming: Annotated[bool, Query(description="Only viewings still ahead.")] = False,
) -> APIResponse[list[VisitResponse]]:
    """Return a page of the caller's viewings."""
    page = await visits.list_for_user(
        user.id, pagination, status=status_filter, upcoming_only=upcoming
    )
    return paginated_response(
        [_to_response(visit) for visit in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Visits retrieved.",
    )


@router.get(
    "/{visit_id}",
    response_model=APIResponse[VisitResponse],
    summary="Get a visit",
    description=(
        "Returns one of the signed-in user's viewings, with the property it "
        "is for.\n\n"
        "A viewing belonging to another account answers 404, not 403: a 403 "
        "would confirm the identifier is real."
    ),
    responses=_NOT_FOUND,
)
async def get_visit(
    visit_id: VisitIdPath, user: ActiveUserDep, visits: VisitServiceDep
) -> APIResponse[VisitResponse]:
    """Return one of the caller's viewings."""
    visit = await visits.get(visit_id, user.id)
    return success_response(_to_response(visit), message="Visit retrieved.")


@router.patch(
    "/{visit_id}",
    response_model=APIResponse[VisitResponse],
    summary="Reschedule a visit",
    description=(
        "Moves a viewing to a new slot. The new slot is validated exactly as a "
        "new booking is.\n\n"
        "Only an open viewing can be moved — one already completed or "
        "cancelled is rejected with a 422."
    ),
    responses=_BOOKING_ERRORS,
)
async def reschedule_visit(
    visit_id: VisitIdPath,
    payload: VisitUpdate,
    user: ActiveUserDep,
    visits: VisitServiceDep,
    properties: PropertyRepositoryDep,
    background: BackgroundTasks,
) -> APIResponse[VisitResponse]:
    """Move one of the caller's viewings."""
    visit = await visits.reschedule(
        visit_id=visit_id,
        user_id=user.id,
        visit_date=payload.visit_date,
        visit_time=payload.visit_time,
        notes=payload.notes,
    )

    listing = await properties.get(visit.property_id)
    visit_date, visit_time = _slot(visit)
    queue_email(
        background,
        EmailType.BOOKING_STATUS,
        Recipient(email=user.email, name=user.first_name, user_id=user.id),
        booking_reference=booking_reference(visit),
        booking_id=visit.id,
        property_title=listing.title if listing else "your viewing",
        visit_date=visit_date,
        visit_time=visit_time,
        status=_status_label(visit.status),
        headline="Your viewing has moved",
        message=f"It is now {visit_date} at {visit_time}.",
        tone="info",
    )
    return success_response(_to_response(visit), message="Visit rescheduled.")


@router.delete(
    "/{visit_id}",
    response_model=APIResponse[VisitResponse],
    summary="Cancel a visit",
    description=(
        "Cancels a viewing, recording the reason when one is given. Free of "
        "charge, at any time.\n\n"
        "The viewing is **kept** with a `cancelled` status rather than "
        "deleted, so the history stays honest. Cancelling one that is already "
        "cancelled succeeds without changing the original reason."
    ),
    responses=_NOT_FOUND,
)
async def cancel_visit(
    visit_id: VisitIdPath,
    user: ActiveUserDep,
    visits: VisitServiceDep,
    properties: PropertyRepositoryDep,
    notifications: NotificationServiceDep,
    background: BackgroundTasks,
    payload: VisitCancel | None = None,
) -> APIResponse[VisitResponse]:
    """Cancel one of the caller's viewings."""
    visit = await visits.cancel(
        visit_id=visit_id, user_id=user.id, reason=payload.reason if payload else None
    )

    listing = await properties.get(visit.property_id)
    visit_date, visit_time = _slot(visit)
    queue_email(
        background,
        EmailType.BOOKING_CANCELLED,
        Recipient(email=user.email, name=user.first_name, user_id=user.id),
        booking_reference=booking_reference(visit),
        property_id=visit.property_id,
        property_title=listing.title if listing else "the property",
        visit_date=visit_date,
        visit_time=visit_time,
        reason=visit.cancellation_reason,
    )
    background.add_task(
        notifications.notify,
        user_id=user.id,
        type=NotificationType.VISIT_CANCELLED,
        title="Visit cancelled",
        message=f"Your viewing on {visit.visit_date} has been cancelled.",
        metadata={"visit_id": str(visit.id)},
    )
    return success_response(_to_response(visit), message="Visit cancelled.")


__all__ = ["router"]
