"""Administration: moderating accounts and reading platform statistics.

Every route here requires a superuser. Actions are deliberately conservative —
nothing deletes a row, and an administrator cannot lock themselves or the last
remaining administrator out of the platform.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, status

from app.common.enums import UserRole
from app.core.constants import Tags
from app.core.dependencies import (
    AdminServiceDep,
    PaginationDep,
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
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.schemas.user import UserResponse
from app.utils.response import paginated_response, success_response

router = APIRouter(prefix="/admin", tags=[Tags.ADMIN.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_FORBIDDEN: ResponseSpec = {status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}}
_NOT_FOUND: ResponseSpec = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}
_ADMIN_ONLY: ResponseSpec = _UNAUTHORIZED | _FORBIDDEN

UserIdPath = Annotated[uuid.UUID, Path(description="Account identifier.")]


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
