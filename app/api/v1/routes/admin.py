"""Administration: moderating accounts and reading platform statistics.

Every route here requires a superuser. Actions are deliberately conservative —
nothing deletes a row, and an administrator cannot lock themselves or the last
remaining administrator out of the platform.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, status

from app.common.enums import EmailStatus, EmailType, UserRole
from app.core.constants import Tags
from app.core.dependencies import (
    AdminServiceDep,
    EmailLogRepositoryDep,
    PaginationDep,
    ReengagementServiceDep,
    SuperuserDep,
    UserServiceDep,
)
from app.schemas.admin import (
    AdminActionResult,
    AdminUserDetail,
    DatabaseStatistics,
    PlatformStatistics,
    UserStatistics,
)
from app.schemas.email import CampaignRunResponse, EmailLogResponse, EmailStatistics
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.schemas.user import UserResponse
from app.utils.datetime_utils import utc_now
from app.utils.response import paginated_response, success_response

router = APIRouter(prefix="/admin", tags=[Tags.ADMIN.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_FORBIDDEN: ResponseSpec = {status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}}
_NOT_FOUND: ResponseSpec = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}
_ADMIN_ONLY: ResponseSpec = _UNAUTHORIZED | _FORBIDDEN

UserIdPath = Annotated[uuid.UUID, Path(description="Account identifier.")]


class Campaign(StrEnum):
    """Which re-engagement campaign to run.

    An enum rather than a free string so that an unknown name is a 422 naming
    the three that exist, rather than a run that quietly does nothing.
    """

    COME_BACK = "come_back"
    MISS_YOU = "miss_you"
    WEEKLY_DIGEST = "weekly_digest"


@router.get(
    "/users",
    response_model=APIResponse[list[UserResponse]],
    summary="List accounts",
    description=(
        "Returns every account, newest first, with pagination metadata in "
        "`meta.pagination`.\n\n"
        "`q` matches email address, username and name. The `is_active` and "
        "`is_verified` flags filter on status, `role` narrows to one "
        "authorisation role, and `include_deleted` brings closed accounts back "
        "into the listing — they are hidden by default because a closed account "
        "is not one an operator is usually looking for."
    ),
    responses=_ADMIN_ONLY,
)
async def list_users(
    _: SuperuserDep,
    admin: AdminServiceDep,
    users: UserServiceDep,
    pagination: PaginationDep,
    q: Annotated[str | None, Query(max_length=200, description="Free-text search.")] = None,
    is_active: Annotated[bool | None, Query(description="Filter on the active flag.")] = None,
    is_verified: Annotated[bool | None, Query(description="Filter on the verified flag.")] = None,
    role: Annotated[UserRole | None, Query(description="Filter on authorisation role.")] = None,
    include_deleted: Annotated[bool, Query(description="Include closed accounts.")] = False,
) -> APIResponse[list[UserResponse]]:
    """Return a page of accounts."""
    page = await admin.list_users(
        pagination,
        term=q,
        is_active=is_active,
        is_verified=is_verified,
        role=role,
        include_deleted=include_deleted,
    )
    return paginated_response(
        [users.to_response(account) for account in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Accounts retrieved.",
    )


@router.get(
    "/users/statistics",
    response_model=APIResponse[UserStatistics],
    summary="Account statistics",
    description=(
        "Returns how many accounts exist, split by active, verified, closed and privileged."
    ),
    responses=_ADMIN_ONLY,
)
async def user_statistics(_: SuperuserDep, admin: AdminServiceDep) -> APIResponse[UserStatistics]:
    """Return account counts by status."""
    return success_response(await admin.user_statistics(), message="Account statistics retrieved.")


@router.get(
    "/users/{user_id}",
    response_model=APIResponse[AdminUserDetail],
    summary="Inspect an account",
    description=(
        "Returns one account — including a closed one — together with how much "
        "it owns: conversations, messages, searches, bookmarks and the model "
        "tokens billed to it."
    ),
    responses=_ADMIN_ONLY | _NOT_FOUND,
)
async def read_user(
    user_id: UserIdPath, _: SuperuserDep, admin: AdminServiceDep
) -> APIResponse[AdminUserDetail]:
    """Return one account and what it owns."""
    return success_response(await admin.user_detail(user_id), message="Account retrieved.")


@router.post(
    "/users/{user_id}/enable",
    response_model=APIResponse[AdminActionResult],
    summary="Enable an account",
    description=(
        "Re-enables a suspended account, and reopens a closed one. Everything "
        "the account owns is still there: closing never removed it."
    ),
    responses=_ADMIN_ONLY | _NOT_FOUND,
)
async def enable_user(
    user_id: UserIdPath, admin_user: SuperuserDep, admin: AdminServiceDep
) -> APIResponse[AdminActionResult]:
    """Re-enable an account."""
    detail = await admin.set_enabled(user_id, enabled=True, acting_admin=admin_user)
    return success_response(
        AdminActionResult(user=detail, action="enabled"), message="Account enabled."
    )


@router.post(
    "/users/{user_id}/disable",
    response_model=APIResponse[AdminActionResult],
    summary="Disable an account",
    description=(
        "Suspends an account: it can no longer sign in or use a token, but "
        "nothing it owns is touched.\n\n"
        "An administrator cannot disable their own account — that is the "
        "quickest way to lock an operator out of the platform they administer."
    ),
    responses=_ADMIN_ONLY | _NOT_FOUND,
)
async def disable_user(
    user_id: UserIdPath, admin_user: SuperuserDep, admin: AdminServiceDep
) -> APIResponse[AdminActionResult]:
    """Suspend an account."""
    detail = await admin.set_enabled(user_id, enabled=False, acting_admin=admin_user)
    return success_response(
        AdminActionResult(user=detail, action="disabled"), message="Account disabled."
    )


@router.delete(
    "/users/{user_id}",
    response_model=APIResponse[AdminActionResult],
    summary="Close an account",
    description=(
        "Closes an account: `is_active` becomes false and `deleted_at` is "
        "stamped. **Nothing is removed** — the conversations, searches and "
        "bookmarks are the user's data, and a mistaken click must be undoable "
        "with `POST /admin/users/{user_id}/enable`.\n\n"
        "Refused for the acting administrator's own account, and for the last "
        "remaining administrator."
    ),
    responses=_ADMIN_ONLY | _NOT_FOUND,
)
async def delete_user(
    user_id: UserIdPath, admin_user: SuperuserDep, admin: AdminServiceDep
) -> APIResponse[AdminActionResult]:
    """Close an account without removing what it owns."""
    detail = await admin.delete_user(user_id, acting_admin=admin_user)
    return success_response(
        AdminActionResult(user=detail, action="closed"), message="Account closed."
    )


@router.get(
    "/statistics",
    response_model=APIResponse[PlatformStatistics],
    summary="Platform statistics",
    description=(
        "Returns the size of the platform — accounts, conversations, messages, "
        "searches and bookmarks — alongside the request and cache counters for "
        "the worker that answered.\n\n"
        "The stored totals are platform-wide; the request and cache figures "
        "describe one process, so behind several workers they will differ "
        "between calls."
    ),
    responses=_ADMIN_ONLY,
)
async def platform_statistics(
    _: SuperuserDep, admin: AdminServiceDep
) -> APIResponse[PlatformStatistics]:
    """Return platform-wide totals and this worker's counters."""
    return success_response(
        await admin.platform_statistics(), message="Platform statistics retrieved."
    )


@router.get(
    "/statistics/database",
    response_model=APIResponse[DatabaseStatistics],
    summary="Database statistics",
    description=(
        "Returns exact row counts per table plus the connection-pool state and "
        "probe latency for PostgreSQL. The counts are exact rather than "
        "estimated: these tables are small enough for that to be cheap, and an "
        "operator comparing two environments wants the real number."
    ),
    responses=_ADMIN_ONLY,
)
async def database_statistics(
    _: SuperuserDep, admin: AdminServiceDep
) -> APIResponse[DatabaseStatistics]:
    """Return row counts and pool state for PostgreSQL."""
    return success_response(
        await admin.database_statistics(), message="Database statistics retrieved."
    )


@router.get(
    "/statistics/cache",
    response_model=APIResponse[dict[str, Any]],
    summary="Cache statistics",
    description=(
        "Returns hit and miss counters for this worker together with what each "
        "cache namespace currently holds. Entry counts come from a scan and are "
        "a snapshot rather than a live figure."
    ),
    responses=_ADMIN_ONLY,
)
async def cache_statistics(_: SuperuserDep, admin: AdminServiceDep) -> APIResponse[dict[str, Any]]:
    """Return cache effectiveness and contents."""
    return success_response(await admin.cache_statistics(), message="Cache statistics retrieved.")


@router.get(
    "/statistics/redis",
    response_model=APIResponse[dict[str, Any]],
    summary="Redis statistics",
    description=(
        "Returns Redis health, probe latency, connection-pool usage and how "
        "many times this worker has had to rebuild its pool. A rising "
        "`reconnects` figure is the first sign of an unstable link."
    ),
    responses=_ADMIN_ONLY,
)
async def redis_statistics(_: SuperuserDep, admin: AdminServiceDep) -> APIResponse[dict[str, Any]]:
    """Return Redis health and pool usage."""
    return success_response(await admin.redis_statistics(), message="Redis statistics retrieved.")


# ----------------------------------------------------------------------
# Email delivery
# ----------------------------------------------------------------------
@router.get(
    "/emails",
    response_model=APIResponse[list[EmailLogResponse]],
    summary="List email delivery attempts (admin)",
    description=(
        "Returns the delivery log, newest first, with pagination metadata in "
        "`meta.pagination`.\n\n"
        "**The message body is not recorded and so is not returned.** An agent "
        "debugging a delivery needs to know what was sent and whether it "
        "arrived, not to be able to read somebody's password-reset link or "
        "verification code out of the log. `payload` holds only non-sensitive "
        "context such as the template name and a booking identifier.\n\n"
        "Filter by `email_type`, by `status`, or by `user_id` to see "
        "everything one account has been sent."
    ),
    responses=_ADMIN_ONLY,
)
async def list_email_logs(
    _: SuperuserDep,
    logs: EmailLogRepositoryDep,
    pagination: PaginationDep,
    user_id: Annotated[uuid.UUID | None, Query(description="Restrict to one account.")] = None,
    email_type: Annotated[EmailType | None, Query(description="Restrict to one kind.")] = None,
    delivery_status: Annotated[
        EmailStatus | None, Query(alias="status", description="Restrict to one outcome.")
    ] = None,
) -> APIResponse[list[EmailLogResponse]]:
    """Return a page of the delivery log."""
    filters: dict[str, Any] = {}
    if user_id is not None:
        filters["user_id"] = user_id
    if email_type is not None:
        filters["email_type"] = email_type
    if delivery_status is not None:
        filters["status"] = delivery_status

    page = await logs.paginate(pagination, filters=filters or None)
    return paginated_response(
        [EmailLogResponse.model_validate(entry) for entry in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Email log retrieved.",
    )


@router.get(
    "/emails/statistics",
    response_model=APIResponse[EmailStatistics],
    summary="Email delivery statistics (admin)",
    description=(
        "Counts delivery attempts by outcome and by kind over the last `days` "
        "days, with `delivery_rate` as the share accepted by the transport.\n\n"
        "Counting by kind matters: a bounce rate that is entirely one template "
        "is a broken template, which is a different problem from a rate spread "
        "evenly across all of them, which is a sending-domain problem.\n\n"
        "`skipped` counts messages that were never attempted because sending "
        "is switched off — that is configuration, not failure, so it is kept "
        "out of `failed` and out of the delivery rate."
    ),
    responses=_ADMIN_ONLY,
)
async def email_statistics(
    _: SuperuserDep,
    logs: EmailLogRepositoryDep,
    days: Annotated[int, Query(ge=1, le=365, description="Window in days.")] = 30,
) -> APIResponse[EmailStatistics]:
    """Return delivery counts over a window."""
    since = utc_now() - timedelta(days=days)
    counts = await logs.statistics(since=since)
    by_type = await logs.counts_by_type(since=since)

    sent = counts.get(EmailStatus.SENT.value, 0)
    failed = counts.get(EmailStatus.FAILED.value, 0)
    skipped = counts.get(EmailStatus.SKIPPED.value, 0)
    pending = counts.get(EmailStatus.PENDING.value, 0)

    # Skipped messages were never attempted, so they belong in neither half of
    # the ratio: counting them as failures would make switching email off look
    # like an outage.
    attempted = sent + failed
    return success_response(
        EmailStatistics(
            total=counts.get("total", 0),
            sent=sent,
            failed=failed,
            pending=pending,
            skipped=skipped,
            delivery_rate=round(sent / attempted, 4) if attempted else 0.0,
            by_type=by_type,
        ),
        message="Email statistics retrieved.",
    )


@router.post(
    "/emails/campaigns/{campaign}/run",
    response_model=APIResponse[CampaignRunResponse],
    summary="Run a re-engagement campaign (admin)",
    description=(
        "Runs one of the three re-engagement campaigns now and reports what it "
        "did. Intended to be driven by a scheduler — the same work the "
        "`scripts/run_campaigns.py` cron entry point performs — and exposed "
        "here so a run can be triggered and inspected without shell access.\\n\\n"
        "**Campaigns:**\\n\\n"
        "- `come_back` — people idle for around a day, but not yet a week. The "
        "window is bounded at both ends so one absence does not earn two "
        "emails.\\n"
        "- `miss_you` — people idle for a week or more.\\n"
        "- `weekly_digest` — everyone who wants it, active or not.\\n\\n"
        "**Four guards apply before anything is sent**, and `skipped` reports "
        "which one stopped each account: the account wants email "
        "(`opted_out`), its address is confirmed, nothing of the kind has gone "
        "out for a fortnight (`cooldown`), and there is something worth "
        "showing (`nothing_to_show`) — a digest with nothing in it is worse "
        "than no digest.\\n\\n"
        "One run is capped so a misconfigured scheduler cannot mail the whole "
        "user base in a loop. `limit` may lower that cap but never raise it.\\n\\n"
        "Sending happens on background tasks, so `sent` counts messages "
        "queued, not messages delivered — check `/admin/emails` for outcomes."
    ),
    responses=_ADMIN_ONLY | {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}},
)
async def run_campaign(
    campaign: Annotated[Campaign, Path(description="Which campaign to run.")],
    _: SuperuserDep,
    reengagement: ReengagementServiceDep,
    limit: Annotated[
        int | None, Query(ge=1, le=1000, description="Lower the batch cap for this run.")
    ] = None,
) -> APIResponse[CampaignRunResponse]:
    """Run one re-engagement campaign and report what it did."""
    runners = {
        Campaign.COME_BACK: reengagement.run_come_back,
        Campaign.MISS_YOU: reengagement.run_miss_you,
        Campaign.WEEKLY_DIGEST: reengagement.run_weekly_digest,
    }
    result = await runners[campaign](limit=limit)
    return success_response(
        CampaignRunResponse(**result.as_dict()),
        message=f"Campaign {campaign.value} finished.",
    )


__all__ = ["router"]
