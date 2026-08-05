"""The signed-in user's notification feed and audit timeline."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Path, Query, status

from app.common.enums import ActivityType, NotificationCategory
from app.core.constants import RECENT_ACTIVITY_LIMIT, Tags
from app.core.dependencies import (
    ActiveUserDep,
    ActivityServiceDep,
    NotificationServiceDep,
    PaginationDep,
)
from app.schemas.platform import (
    ActivityResponse,
    ClearedResponse,
    MarkedReadResponse,
    NotificationResponse,
    UnreadCountResponse,
)
from app.schemas.response import APIResponse, ResponseSpec, error_responses
from app.utils.response import paginated_response, success_response

router = APIRouter()

_AUTH: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED)
_NOT_FOUND: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND)

NotificationIdPath = Annotated[uuid.UUID, Path(description="Notification identifier.")]

notifications_router = APIRouter(prefix="/notifications", tags=[Tags.NOTIFICATIONS.value])
activity_router = APIRouter(prefix="/activity", tags=[Tags.ACTIVITY.value])


# ----------------------------------------------------------------------
# Notifications
# ----------------------------------------------------------------------
@notifications_router.get(
    "",
    response_model=APIResponse[list[NotificationResponse]],
    summary="List my notifications",
    description=(
        "Returns the signed-in user's feed, newest first, with pagination "
        "metadata in `meta.pagination`.\n\n"
        "Filter with `category` to show one grouping, or `unread=true` for "
        "only what has not been seen.\n\n"
        "Each entry carries an `icon` identifier and an optional `action_url` "
        "for the interface to navigate to when it is clicked."
    ),
    responses=_AUTH,
)
async def list_notifications(
    user: ActiveUserDep,
    notifications: NotificationServiceDep,
    pagination: PaginationDep,
    category: Annotated[
        NotificationCategory | None, Query(description="Restrict to one grouping.")
    ] = None,
    unread: Annotated[bool, Query(description="Only entries not yet seen.")] = False,
) -> APIResponse[list[NotificationResponse]]:
    """Return a page of the caller's notifications."""
    page = await notifications.list_for_user(
        user.id, pagination, category=category, unread_only=unread
    )
    return paginated_response(
        [NotificationResponse.model_validate(item) for item in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Notifications retrieved.",
    )


@notifications_router.get(
    "/unread-count",
    response_model=APIResponse[UnreadCountResponse],
    summary="My unread count",
    description=(
        "Returns how many entries the signed-in user has not seen, in total "
        "and per grouping.\n\n"
        "The total is **cached** — a badge is read on nearly every page load "
        "while it changes rarely — and adjusted as entries are read or "
        "removed. A cache miss falls back to counting in the database, so the "
        "number is always correct, just occasionally slower."
    ),
    responses=_AUTH,
)
async def unread_count(
    user: ActiveUserDep, notifications: NotificationServiceDep
) -> APIResponse[UnreadCountResponse]:
    """Return the caller's unread count."""
    return success_response(
        UnreadCountResponse(
            unread=await notifications.unread_count(user.id),
            by_category=await notifications.breakdown(user.id),
        ),
        message="Unread count retrieved.",
    )


@notifications_router.patch(
    "/read-all",
    response_model=APIResponse[MarkedReadResponse],
    summary="Mark everything read",
    description=(
        "Marks every unread entry as seen and returns how many changed.\n\n"
        "Only unread rows are touched, so the `read_at` stamps already on "
        "earlier entries are preserved and the returned count is meaningful."
    ),
    responses=_AUTH,
)
async def mark_all_read(
    user: ActiveUserDep, notifications: NotificationServiceDep
) -> APIResponse[MarkedReadResponse]:
    """Mark the caller's whole feed as read."""
    updated = await notifications.mark_all_read(user.id)
    return success_response(
        MarkedReadResponse(updated=updated), message=f"Marked {updated} notification(s) read."
    )


@notifications_router.patch(
    "/{notification_id}/read",
    response_model=APIResponse[NotificationResponse],
    summary="Mark one read",
    description=(
        "Marks a single entry as seen.\n\n"
        "**Idempotent** — marking an already-read entry succeeds and leaves "
        "its original `read_at` intact.\n\n"
        "An entry belonging to another account answers 404, not 403: a 403 "
        "would confirm the identifier is real."
    ),
    responses=_NOT_FOUND,
)
async def mark_read(
    notification_id: NotificationIdPath,
    user: ActiveUserDep,
    notifications: NotificationServiceDep,
) -> APIResponse[NotificationResponse]:
    """Mark one of the caller's notifications as read."""
    notification = await notifications.mark_read(notification_id, user.id)
    return success_response(
        NotificationResponse.model_validate(notification), message="Notification marked read."
    )


@notifications_router.delete(
    "/{notification_id}",
    response_model=APIResponse[ClearedResponse],
    summary="Delete a notification",
    description="Removes one entry from the signed-in user's feed.",
    responses=_NOT_FOUND,
)
async def delete_notification(
    notification_id: NotificationIdPath,
    user: ActiveUserDep,
    notifications: NotificationServiceDep,
) -> APIResponse[ClearedResponse]:
    """Remove one of the caller's notifications."""
    await notifications.delete(notification_id, user.id)
    return success_response(ClearedResponse(deleted=1), message="Notification deleted.")


@notifications_router.delete(
    "",
    response_model=APIResponse[ClearedResponse],
    summary="Clear my notifications",
    description="Removes every entry from the signed-in user's feed. This cannot be undone.",
    responses=_AUTH,
)
async def clear_notifications(
    user: ActiveUserDep, notifications: NotificationServiceDep
) -> APIResponse[ClearedResponse]:
    """Empty the caller's feed."""
    removed = await notifications.clear(user.id)
    return success_response(
        ClearedResponse(deleted=removed), message=f"Cleared {removed} notification(s)."
    )


# ----------------------------------------------------------------------
# Activity
# ----------------------------------------------------------------------
@activity_router.get(
    "",
    response_model=APIResponse[list[ActivityResponse]],
    summary="My activity timeline",
    description=(
        "Returns the signed-in user's audit timeline, newest first, with "
        "pagination metadata in `meta.pagination`.\n\n"
        "Every entry records what was done, when, and — where the deployment "
        "sits behind a trusted proxy — the address and client it came from. "
        "Filter with `type` to show one kind of action.\n\n"
        "The timeline is append-only: nothing edits an entry in place, because "
        "a record that can be quietly rewritten is not an audit trail."
    ),
    responses=_AUTH,
)
async def list_activity(
    user: ActiveUserDep,
    activity: ActivityServiceDep,
    pagination: PaginationDep,
    type: Annotated[
        ActivityType | None, Query(description="Restrict to one kind of action.")
    ] = None,
) -> APIResponse[list[ActivityResponse]]:
    """Return a page of the caller's timeline."""
    page = await activity.list_for_user(user.id, pagination, activity_type=type)
    return paginated_response(
        [ActivityResponse.model_validate(item) for item in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Activity retrieved.",
    )


@activity_router.get(
    "/recent",
    response_model=APIResponse[list[ActivityResponse]],
    summary="My recent activity",
    description=(
        "Returns the signed-in user's most recent actions without pagination — "
        "the shape a dashboard widget wants."
    ),
    responses=_AUTH,
)
async def recent_activity(
    user: ActiveUserDep,
    activity: ActivityServiceDep,
    limit: Annotated[
        int, Query(ge=1, le=100, description="Largest number of entries.")
    ] = RECENT_ACTIVITY_LIMIT,
) -> APIResponse[list[ActivityResponse]]:
    """Return the caller's most recent actions."""
    entries = await activity.recent(user.id, limit=limit)
    return success_response(
        [ActivityResponse.model_validate(entry) for entry in entries],
        message="Recent activity retrieved.",
    )


@activity_router.delete(
    "",
    response_model=APIResponse[ClearedResponse],
    summary="Clear my timeline",
    description=(
        "Erases the signed-in user's activity history. This cannot be undone.\n\n"
        "Erasing the timeline does **not** erase the records it describes: the "
        "conversations, tickets and visits themselves are untouched."
    ),
    responses=_AUTH,
)
async def clear_activity(
    user: ActiveUserDep, activity: ActivityServiceDep
) -> APIResponse[ClearedResponse]:
    """Erase the caller's timeline."""
    removed = await activity.clear(user.id)
    return success_response(
        ClearedResponse(deleted=removed), message=f"Cleared {removed} activity entries."
    )


router.include_router(notifications_router)
router.include_router(activity_router)

__all__ = ["router"]
