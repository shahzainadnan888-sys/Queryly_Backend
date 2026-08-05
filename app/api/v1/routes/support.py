"""Customer support: tickets, complaints, refunds, escalation and FAQs."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Path, Query, status

from app.common.enums import (
    ActivityType,
    ComplaintStatus,
    NotificationType,
    RefundStatus,
    TicketCategory,
    TicketStatus,
)
from app.core.constants import Tags
from app.core.dependencies import (
    ActiveUserDep,
    ActivityServiceDep,
    ComplaintServiceDep,
    FaqServiceDep,
    NotificationServiceDep,
    PaginationDep,
    RefundServiceDep,
    TicketServiceDep,
)
from app.schemas.response import APIResponse, ResponseSpec, error_responses
from app.schemas.support import (
    ComplaintCreate,
    ComplaintResponse,
    EscalationRequest,
    EscalationResponse,
    FaqResponse,
    RefundCreate,
    RefundResponse,
    RefundSummary,
    TicketCreate,
    TicketResponse,
)
from app.utils.response import paginated_response, success_response

router = APIRouter(prefix="/support", tags=[Tags.SUPPORT.value])

_AUTH: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED)
_NOT_FOUND: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND)
_CONFLICT: ResponseSpec = error_responses(
    status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND, status.HTTP_409_CONFLICT
)

TicketIdPath = Annotated[uuid.UUID, Path(description="Ticket identifier.")]


# ----------------------------------------------------------------------
# FAQs — public
# ----------------------------------------------------------------------
@router.get(
    "/faqs",
    response_model=APIResponse[list[FaqResponse]],
    summary="List answered questions",
    description=(
        "Returns the answered-questions library. Answers are **Markdown** and "
        "may contain headings, lists and tables.\n\n"
        "`q` searches questions, keywords and bodies, best match first. "
        "`category` narrows to one grouping — call `/support/faqs/categories` "
        "for the list.\n\n"
        "These are the same answers the AI assistant quotes, so a help centre "
        "built on this endpoint can never contradict the assistant.\n\n"
        "This endpoint is **public**."
    ),
)
async def list_faqs(
    faqs: FaqServiceDep,
    q: Annotated[str | None, Query(max_length=200, description="Free-text term.")] = None,
    category: Annotated[str | None, Query(description="Restrict to one category.")] = None,
    limit: Annotated[int | None, Query(ge=1, le=100, description="Maximum entries.")] = None,
) -> APIResponse[list[FaqResponse]]:
    """Return the matching answered questions."""
    entries = faqs.list_entries(term=q, category=category, limit=limit)
    return success_response(
        [FaqResponse.model_validate(entry, from_attributes=True) for entry in entries],
        message="Answered questions retrieved.",
    )


@router.get(
    "/faqs/categories",
    response_model=APIResponse[list[str]],
    summary="List FAQ categories",
    description="Returns the categories the answered-questions library is grouped into.",
)
async def list_faq_categories(faqs: FaqServiceDep) -> APIResponse[list[str]]:
    """Return the FAQ categories."""
    return success_response(list(faqs.categories()), message="Categories retrieved.")


# ----------------------------------------------------------------------
# Tickets
# ----------------------------------------------------------------------
@router.post(
    "/tickets",
    response_model=APIResponse[TicketResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Raise a support ticket",
    description=(
        "Opens a ticket against the signed-in user's account and returns it "
        "with a `ticket_number` — a short reference such as `QRY-8F3A21` that "
        "a customer can quote.\n\n"
        "Omit `priority` and it is derived from the category: a payment or "
        "refund problem opens at `high`, everything else at `normal`. A "
        "customer should not have to know to raise the priority on something "
        "that is costing them money."
    ),
    responses=_AUTH,
)
async def create_ticket(
    payload: TicketCreate,
    user: ActiveUserDep,
    tickets: TicketServiceDep,
    notifications: NotificationServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
) -> APIResponse[TicketResponse]:
    """Raise a ticket for the caller."""
    ticket = await tickets.create(
        user_id=user.id,
        category=payload.category,
        subject=payload.subject,
        description=payload.description,
        priority=payload.priority,
    )
    background.add_task(
        notifications.notify,
        user_id=user.id,
        type=NotificationType.SUPPORT_TICKET_CREATED,
        title=f"Ticket {ticket.ticket_number} raised",
        message=ticket.subject,
        action_url=f"/support/tickets/{ticket.id}",
        metadata={"ticket_id": str(ticket.id), "ticket_number": ticket.ticket_number},
    )
    background.add_task(
        activity.record,
        user_id=user.id,
        activity_type=ActivityType.SUPPORT_TICKET,
        title=f"Raised support ticket {ticket.ticket_number}",
        description=ticket.subject,
        metadata={"ticket_id": str(ticket.id)},
    )
    return success_response(
        TicketResponse.model_validate(ticket),
        message=f"Ticket {ticket.ticket_number} raised.",
    )


@router.get(
    "/tickets",
    response_model=APIResponse[list[TicketResponse]],
    summary="List my tickets",
    description=(
        "Returns the signed-in user's tickets, newest first, with pagination "
        "metadata in `meta.pagination`.\n\n"
        "Filter by `status` or `category`, or pass `q` to match the reference, "
        "subject and body."
    ),
    responses=_AUTH,
)
async def list_tickets(
    user: ActiveUserDep,
    tickets: TicketServiceDep,
    pagination: PaginationDep,
    status_filter: Annotated[
        TicketStatus | None, Query(alias="status", description="Lifecycle state.")
    ] = None,
    category: Annotated[TicketCategory | None, Query(description="Subject area.")] = None,
    q: Annotated[str | None, Query(max_length=200, description="Free-text term.")] = None,
) -> APIResponse[list[TicketResponse]]:
    """Return a page of the caller's tickets."""
    page = await tickets.list_for_user(
        user.id, pagination, status=status_filter, category=category, term=q
    )
    return paginated_response(
        [TicketResponse.model_validate(ticket) for ticket in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Tickets retrieved.",
    )


@router.get(
    "/tickets/{ticket_id}",
    response_model=APIResponse[TicketResponse],
    summary="Get a ticket",
    description=(
        "Returns one of the signed-in user's tickets.\n\n"
        "A ticket belonging to another account answers 404, not 403 — a 403 "
        "would confirm the identifier is real and let someone enumerate other "
        "customers' tickets."
    ),
    responses=_NOT_FOUND,
)
async def get_ticket(
    ticket_id: TicketIdPath, user: ActiveUserDep, tickets: TicketServiceDep
) -> APIResponse[TicketResponse]:
    """Return one of the caller's tickets."""
    ticket = await tickets.get(ticket_id, user.id)
    return success_response(TicketResponse.model_validate(ticket), message="Ticket retrieved.")


# ----------------------------------------------------------------------
# Complaints
# ----------------------------------------------------------------------
@router.post(
    "/complaints",
    response_model=APIResponse[ComplaintResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Submit a complaint",
    description=(
        "Records a complaint and raises a ticket to track it, so the customer "
        "has one reference to quote whichever way they got in touch.\n\n"
        "Pass `ticket_id` to attach the complaint to a ticket that already "
        "exists instead of opening another."
    ),
    responses=_NOT_FOUND,
)
async def create_complaint(
    payload: ComplaintCreate,
    user: ActiveUserDep,
    complaints: ComplaintServiceDep,
    notifications: NotificationServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
) -> APIResponse[ComplaintResponse]:
    """Record a complaint for the caller."""
    complaint = await complaints.submit(
        user_id=user.id,
        complaint_type=payload.complaint_type,
        description=payload.description,
        subject=payload.subject,
        ticket_id=payload.ticket_id,
    )
    background.add_task(
        notifications.notify,
        user_id=user.id,
        type=NotificationType.COMPLAINT_CREATED,
        title="Complaint submitted",
        message="We have your complaint and will review it shortly.",
        metadata={"complaint_id": str(complaint.id), "ticket_id": str(complaint.ticket_id)},
    )
    background.add_task(
        activity.record,
        user_id=user.id,
        activity_type=ActivityType.COMPLAINT,
        title="Submitted a complaint",
        metadata={"complaint_id": str(complaint.id)},
    )
    return success_response(
        ComplaintResponse.model_validate(complaint), message="Complaint submitted."
    )


@router.get(
    "/complaints",
    response_model=APIResponse[list[ComplaintResponse]],
    summary="List my complaints",
    description=(
        "Returns the signed-in user's complaints, newest first, with "
        "pagination metadata in `meta.pagination`."
    ),
    responses=_AUTH,
)
async def list_complaints(
    user: ActiveUserDep,
    complaints: ComplaintServiceDep,
    pagination: PaginationDep,
    status_filter: Annotated[
        ComplaintStatus | None, Query(alias="status", description="Review state.")
    ] = None,
) -> APIResponse[list[ComplaintResponse]]:
    """Return a page of the caller's complaints."""
    page = await complaints.list_for_user(user.id, pagination, status=status_filter)
    return paginated_response(
        [ComplaintResponse.model_validate(item) for item in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Complaints retrieved.",
    )


# ----------------------------------------------------------------------
# Refunds
# ----------------------------------------------------------------------
@router.post(
    "/refunds",
    response_model=APIResponse[RefundResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Request a refund",
    description=(
        "Opens a refund request and raises a ticket to track it.\n\n"
        "The request moves through **pending → approved → processing → "
        "completed**, or is **rejected** with a reason. It opens as `pending`.\n\n"
        "`amount` is a decimal string, never a float — this figure is quoted "
        "back to the customer and would be reconciled against a payment "
        "processor, and binary rounding has no place in either."
    ),
    responses=_NOT_FOUND,
)
async def create_refund(
    payload: RefundCreate,
    user: ActiveUserDep,
    refunds: RefundServiceDep,
    notifications: NotificationServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
) -> APIResponse[RefundResponse]:
    """Open a refund request for the caller."""
    refund = await refunds.request(
        user_id=user.id,
        amount=payload.amount,
        reason=payload.reason,
        currency=payload.currency,
        ticket_id=payload.ticket_id,
    )
    background.add_task(
        notifications.notify,
        user_id=user.id,
        type=NotificationType.REFUND_REQUESTED,
        title="Refund request opened",
        message=f"We are reviewing your request for {refund.currency} {refund.amount:,.2f}.",
        metadata={"refund_id": str(refund.id), "ticket_id": str(refund.ticket_id)},
    )
    background.add_task(
        activity.record,
        user_id=user.id,
        activity_type=ActivityType.REFUND,
        title="Requested a refund",
        metadata={"refund_id": str(refund.id), "amount": str(refund.amount)},
    )
    return success_response(RefundResponse.model_validate(refund), message="Refund request opened.")


@router.get(
    "/refunds",
    response_model=APIResponse[list[RefundResponse]],
    summary="List my refund requests",
    description=(
        "Returns the signed-in user's refund requests, newest first, with "
        "pagination metadata in `meta.pagination`."
    ),
    responses=_AUTH,
)
async def list_refunds(
    user: ActiveUserDep,
    refunds: RefundServiceDep,
    pagination: PaginationDep,
    status_filter: Annotated[
        RefundStatus | None, Query(alias="status", description="Workflow state.")
    ] = None,
) -> APIResponse[list[RefundResponse]]:
    """Return a page of the caller's refund requests."""
    page = await refunds.list_for_user(user.id, pagination, status=status_filter)
    return paginated_response(
        [RefundResponse.model_validate(item) for item in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Refund requests retrieved.",
    )


@router.get(
    "/refunds/summary",
    response_model=APIResponse[RefundSummary],
    summary="My refund position",
    description=(
        "Returns how many refund requests are still awaiting a decision and "
        "what they are worth in total."
    ),
    responses=_AUTH,
)
async def refund_summary(
    user: ActiveUserDep, refunds: RefundServiceDep
) -> APIResponse[RefundSummary]:
    """Return the caller's refund position."""
    summary = await refunds.summary(user.id)
    return success_response(
        RefundSummary.model_validate(summary), message="Refund summary retrieved."
    )


# ----------------------------------------------------------------------
# Escalation
# ----------------------------------------------------------------------
@router.post(
    "/escalate",
    response_model=APIResponse[EscalationResponse],
    summary="Escalate to a human agent",
    description=(
        "Hands a conversation to a human agent and returns a reference plus an "
        "expected wait.\n\n"
        "Pass `ticket_id` to escalate an existing ticket. Omit it and a ticket "
        "is raised first, so a customer who has not filed anything can still "
        "reach a person in one call.\n\n"
        "The ticket is marked escalated and lifted to `high` priority. An "
        "already-resolved ticket is rejected with a 409 — raise a new one."
    ),
    responses=_CONFLICT,
)
async def escalate(
    payload: EscalationRequest, user: ActiveUserDep, tickets: TicketServiceDep
) -> APIResponse[EscalationResponse]:
    """Hand the caller's ticket to a human agent."""
    ticket_id = payload.ticket_id
    if ticket_id is None:
        created = await tickets.create(
            user_id=user.id,
            category=TicketCategory.OTHER,
            subject="Escalation to a human agent",
            description=payload.reason or "The customer asked to speak to a person.",
        )
        ticket_id = created.id

    escalation = await tickets.escalate(ticket_id=ticket_id, user_id=user.id, reason=payload.reason)
    return success_response(
        EscalationResponse(
            ticket=TicketResponse.model_validate(escalation.ticket),
            reference=escalation.reference,
            estimated_wait_minutes=escalation.estimated_wait_minutes,
            message=escalation.message,
        ),
        message="Escalated to a human agent.",
    )


__all__ = ["router"]
