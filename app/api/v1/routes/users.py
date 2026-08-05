"""User profile and account-management endpoints.

Every route here requires authentication. The signed-in account is resolved
from the bearer token, never from a path or body parameter, so one user can
never read or edit another's profile — the only cross-account reads are the
public profile and the administrator listing.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Path, Query, UploadFile, status

from app.common.enums import EmailType, OtpPurpose, UserRole
from app.core.constants import ALLOWED_IMAGE_TYPES, UPLOAD_CHUNK_SIZE, Tags
from app.core.dependencies import (
    ActiveUserDep,
    CurrentUserDep,
    PaginationDep,
    SettingsDep,
    SuperuserDep,
    TokenPayloadDep,
    TokenServiceDep,
    UserServiceDep,
    VerificationServiceDep,
)
from app.core.exceptions import FileTooLargeError
from app.schemas.auth import OperationResult
from app.schemas.email import (
    EmailChangeRequest,
    EmailChangeStatus,
    OtpIssued,
    OtpVerifyRequest,
)
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.schemas.user import (
    AccountInfoResponse,
    DeleteAccountRequest,
    ProfileImageResponse,
    PublicUserResponse,
    UpdateUserRequest,
    UserResponse,
)
from app.services.email_dispatcher import Recipient
from app.services.email_dispatcher import queue as queue_email
from app.utils.response import paginated_response, success_response
from app.utils.strings import mask_email

router = APIRouter(prefix="/users", tags=[Tags.USERS.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_FORBIDDEN: ResponseSpec = {status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}}
_NOT_FOUND: ResponseSpec = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}
_CONFLICT: ResponseSpec = {status.HTTP_409_CONFLICT: {"model": ErrorResponse}}
_TOO_MANY: ResponseSpec = {status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse}}
_BAD_REQUEST: ResponseSpec = {status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse}}
_CONFLICT: ResponseSpec = {status.HTTP_409_CONFLICT: {"model": ErrorResponse}}
_UNPROCESSABLE: ResponseSpec = {status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse}}
_TOO_LARGE: ResponseSpec = {status.HTTP_413_CONTENT_TOO_LARGE: {"model": ErrorResponse}}


# ----------------------------------------------------------------------
# Administration
#
# Declared before "/{user_id}" so the literal segments win the route match.
# ----------------------------------------------------------------------
@router.get(
    "",
    response_model=APIResponse[list[UserResponse]],
    tags=[Tags.ADMIN.value],
    summary="Search accounts (admin)",
    description=(
        "Lists accounts with pagination, filtering and sorting. Restricted to "
        "superusers.\n\n"
        "`q` matches the email address, the handle and the name columns, "
        "case-insensitively. Sort with `sort_by` (`created_at`, `updated_at`, "
        "`email`, `username`, `last_login`, `deleted_at`) and `sort_order`. "
        "Closed accounts are hidden unless `include_deleted=true`."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def search_users(
    _: SuperuserDep,
    users: UserServiceDep,
    pagination: PaginationDep,
    q: Annotated[
        str | None, Query(max_length=200, description="Free-text term.", examples=["mubashir"])
    ] = None,
    is_active: Annotated[bool | None, Query(description="Filter by active state.")] = None,
    is_verified: Annotated[bool | None, Query(description="Filter by verified state.")] = None,
    role: Annotated[UserRole | None, Query(description="Filter by authorisation role.")] = None,
    include_deleted: Annotated[bool, Query(description="Include closed accounts.")] = False,
) -> APIResponse[list[UserResponse]]:
    """Return a page of accounts matching the query."""
    page = await users.search_users(
        pagination,
        term=q,
        is_active=is_active,
        is_verified=is_verified,
        role=role,
        include_deleted=include_deleted,
    )
    return paginated_response(
        [users.to_response(user) for user in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Accounts retrieved.",
    )


@router.get(
    "/statistics",
    response_model=APIResponse[dict[str, int]],
    tags=[Tags.ADMIN.value],
    summary="Account statistics (admin)",
    description="Returns how many accounts are active, inactive and closed.",
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def account_statistics(_: SuperuserDep, users: UserServiceDep) -> APIResponse[dict[str, int]]:
    """Return account counts by state."""
    return success_response(await users.account_statistics(), message="Statistics retrieved.")


# ----------------------------------------------------------------------
# The signed-in account
# ----------------------------------------------------------------------
@router.get(
    "/me",
    response_model=APIResponse[UserResponse],
    summary="Get my profile",
    description="Returns the full profile of the signed-in account.",
    responses=_UNAUTHORIZED,
)
async def read_my_profile(user: CurrentUserDep, users: UserServiceDep) -> APIResponse[UserResponse]:
    """Return the caller's own profile."""
    return success_response(users.to_response(user), message="Profile retrieved.")


@router.patch(
    "/me",
    response_model=APIResponse[UserResponse],
    summary="Update my profile",
    description=(
        "Applies a partial update to the signed-in account.\n\n"
        "Only the fields present in the body are written: omitting a field "
        "leaves it untouched, while sending `null` clears it. Changing the "
        "email address resets the account to unverified. The handle and the "
        "address must both be unused."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN | _CONFLICT | _UNPROCESSABLE,
)
async def update_my_profile(
    payload: UpdateUserRequest, user: ActiveUserDep, users: UserServiceDep
) -> APIResponse[UserResponse]:
    """Apply a partial profile update for the caller."""
    return success_response(
        await users.update_profile(user, payload), message="Profile updated successfully."
    )


@router.delete(
    "/me",
    response_model=APIResponse[OperationResult],
    summary="Close my account",
    description=(
        "Closes the signed-in account.\n\n"
        "This is a **soft delete**: the record is kept, `is_active` becomes "
        "`false` and `deleted_at` is stamped, so nothing the account owns is "
        "lost. The current password and an explicit `confirm: true` are "
        "required, and the caller's tokens are revoked immediately."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN | _UNPROCESSABLE,
)
async def delete_my_account(
    payload: DeleteAccountRequest,
    user: ActiveUserDep,
    users: UserServiceDep,
    tokens: TokenServiceDep,
    token: TokenPayloadDep,
) -> APIResponse[OperationResult]:
    """Soft-delete the caller's account and end the session."""
    await users.delete_account(user, payload)
    await tokens.revoke(token)
    return success_response(
        OperationResult(detail="Account closed successfully."),
        message="Account closed successfully.",
    )


@router.get(
    "/me/account",
    response_model=APIResponse[AccountInfoResponse],
    summary="Get my account information",
    description="Returns account status and preferences, without the profile content.",
    responses=_UNAUTHORIZED,
)
async def read_my_account(
    user: CurrentUserDep, users: UserServiceDep
) -> APIResponse[AccountInfoResponse]:
    """Return the caller's account information."""
    return success_response(users.to_account_info(user), message="Account information retrieved.")


@router.post(
    "/me/deactivate",
    response_model=APIResponse[OperationResult],
    summary="Deactivate my account",
    description=(
        "Suspends the signed-in account without closing it: `is_active` becomes "
        "`false` while `deleted_at` stays unset. Sign-in is refused until an "
        "administrator reactivates it. The caller's tokens are revoked."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def deactivate_my_account(
    user: ActiveUserDep,
    users: UserServiceDep,
    tokens: TokenServiceDep,
    token: TokenPayloadDep,
) -> APIResponse[OperationResult]:
    """Deactivate the caller's account and end the session."""
    await users.deactivate_account(user)
    await tokens.revoke(token)
    return success_response(
        OperationResult(detail="Account deactivated successfully."),
        message="Account deactivated successfully.",
    )


# ----------------------------------------------------------------------
# Profile picture
# ----------------------------------------------------------------------
@router.post(
    "/me/profile-picture",
    response_model=APIResponse[ProfileImageResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Upload my profile picture",
    description=(
        "Stores a profile picture for the signed-in account.\n\n"
        "Accepts JPG, JPEG, PNG and WEBP up to 5 MB. The format is determined "
        "from the file's bytes, so renaming a file or spoofing its content type "
        "does not get it past validation. Any previous picture is deleted once "
        "the new one is stored."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN | _TOO_LARGE | _UNPROCESSABLE,
)
async def upload_my_profile_picture(
    user: ActiveUserDep,
    users: UserServiceDep,
    config: SettingsDep,
    file: Annotated[
        UploadFile,
        File(description=f"Image file. Allowed: {', '.join(sorted(ALLOWED_IMAGE_TYPES))}."),
    ],
) -> APIResponse[ProfileImageResponse]:
    """Validate, store and attach a profile picture."""
    content = await _read_upload(file, limit=config.MAX_UPLOAD_SIZE_BYTES)
    result = await users.upload_profile_picture(user, content, declared_type=file.content_type)
    return success_response(result, message="Profile picture uploaded successfully.")


@router.delete(
    "/me/profile-picture",
    response_model=APIResponse[UserResponse],
    summary="Remove my profile picture",
    description="Detaches and deletes the profile picture of the signed-in account.",
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def delete_my_profile_picture(
    user: ActiveUserDep, users: UserServiceDep
) -> APIResponse[UserResponse]:
    """Remove the caller's profile picture."""
    return success_response(
        await users.remove_profile_picture(user), message="Profile picture removed."
    )


# ----------------------------------------------------------------------
# Changing the email address
# ----------------------------------------------------------------------
@router.post(
    "/me/email",
    response_model=APIResponse[OtpIssued],
    summary="Request an email-address change",
    description=(
        "Starts moving the signed-in account to a different email address.\n\n"
        "**The account keeps its current address until the code is entered.** "
        "A typo in the new address would otherwise lock somebody out of their "
        "own account, since the confirmation would go somewhere they cannot "
        "read. Until then the pending address is reported by `GET "
        "/users/me/email`, and the change can be abandoned with `DELETE`.\n\n"
        "The code goes to the **new** address: confirming an address means "
        "proving you can read mail sent to it. It expires after 10 minutes, "
        "and the same 60-second cooldown and hourly cap as the verification "
        "code apply.\n\n"
        "An address already registered to another account is refused with "
        "`409` — the address has to be free at the moment the change is "
        "requested, and is checked again when it completes."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN | _CONFLICT | _TOO_MANY | _BAD_REQUEST,
)
async def request_email_change(
    payload: EmailChangeRequest,
    user: ActiveUserDep,
    verification: VerificationServiceDep,
    background: BackgroundTasks,
) -> APIResponse[OtpIssued]:
    """Send a confirmation code to a new email address."""
    issued = await verification.issue_email_change_code(user, payload.new_email)
    queue_email(
        background,
        EmailType.EMAIL_CHANGE,
        Recipient(email=issued.email, name=user.first_name, user_id=user.id),
        code=issued.code,
        current_email=user.email,
    )
    return success_response(
        OtpIssued(
            email=mask_email(issued.email),
            purpose=OtpPurpose.EMAIL_CHANGE,
            expires_in=issued.expires_in,
            resend_after=issued.resend_after,
        ),
        message="A confirmation code has been sent to the new address.",
    )


@router.post(
    "/me/email/confirm",
    response_model=APIResponse[UserResponse],
    summary="Confirm an email-address change",
    description=(
        "Completes the change using the code sent to the new address.\n\n"
        "The address is checked for availability again here, not only when the "
        "change was requested: ten minutes is long enough for somebody else to "
        "register it, and the outstanding change is cancelled rather than "
        "overwriting them.\n\n"
        "**The old address is told the change happened.** Otherwise taking "
        "over an account and moving it to another address leaves the owner "
        "with no witness — the mailbox they would have been warned on is the "
        "one that stops receiving anything.\n\n"
        "The new address is treated as verified: it has just been proven, "
        "which is more than the old flag ever established about it."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN | _CONFLICT | _BAD_REQUEST,
)
async def confirm_email_change(
    payload: OtpVerifyRequest,
    user: ActiveUserDep,
    verification: VerificationServiceDep,
    users: UserServiceDep,
    background: BackgroundTasks,
) -> APIResponse[UserResponse]:
    """Move the account to its pending email address."""
    previous = user.email
    updated = await verification.confirm_email_change(user, payload.code)

    queue_email(
        background,
        EmailType.EMAIL_CHANGED_NOTICE,
        Recipient(email=previous, name=updated.first_name, user_id=updated.id),
        new_email=mask_email(updated.email),
    )
    queue_email(
        background,
        EmailType.WELCOME,
        Recipient(email=updated.email, name=updated.first_name, user_id=updated.id),
    )
    return success_response(
        users.to_response(updated), message="Email address changed successfully."
    )


@router.get(
    "/me/email",
    response_model=APIResponse[EmailChangeStatus],
    summary="Get my email-address change status",
    description=(
        "Reports the address currently on the account and the one awaiting "
        "confirmation, if any. `pending_email` is `null` when no change is "
        "outstanding."
    ),
    responses=_UNAUTHORIZED,
)
async def read_email_change_status(user: CurrentUserDep) -> APIResponse[EmailChangeStatus]:
    """Report any outstanding address change."""
    return success_response(
        EmailChangeStatus(current_email=user.email, pending_email=user.pending_email),
        message="Email status retrieved.",
    )


@router.delete(
    "/me/email",
    response_model=APIResponse[OperationResult],
    summary="Cancel an email-address change",
    description=(
        "Abandons an outstanding change and invalidates its code. Safe to call "
        "when nothing is outstanding."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def cancel_email_change(
    user: ActiveUserDep, verification: VerificationServiceDep
) -> APIResponse[OperationResult]:
    """Abandon an outstanding address change."""
    await verification.cancel_email_change(user)
    return success_response(
        OperationResult(detail="The pending email change was cancelled."),
        message="Email change cancelled.",
    )


# ----------------------------------------------------------------------
# Other accounts
# ----------------------------------------------------------------------
@router.get(
    "/{user_id}",
    response_model=APIResponse[PublicUserResponse],
    summary="Get a public profile",
    description=(
        "Returns what another signed-in user may see about an account: handle, "
        "display name, bio, picture and coarse location.\n\n"
        "The email address, the account flags, the audit timestamps and every "
        "internal identifier are withheld. Closed and deactivated accounts "
        "report `404`, so the endpoint cannot confirm that an identifier was "
        "ever in use."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def read_public_profile(
    user_id: Annotated[uuid.UUID, Path(description="Account identifier.")],
    _: ActiveUserDep,
    users: UserServiceDep,
) -> APIResponse[PublicUserResponse]:
    """Return the public profile of another account."""
    return success_response(await users.get_public_profile(user_id), message="Profile retrieved.")


@router.post(
    "/{user_id}/reactivate",
    response_model=APIResponse[UserResponse],
    tags=[Tags.ADMIN.value],
    summary="Reactivate an account (admin)",
    description=(
        "Reopens a deactivated or closed account: `is_active` becomes `true` "
        "and `deleted_at` is cleared. Restricted to superusers."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN | _NOT_FOUND,
)
async def reactivate_account(
    user_id: uuid.UUID, _: SuperuserDep, users: UserServiceDep
) -> APIResponse[UserResponse]:
    """Reopen an account on behalf of an administrator."""
    return success_response(
        await users.reactivate_account(user_id), message="Account reactivated successfully."
    )


async def _read_upload(file: UploadFile, *, limit: int) -> bytes:
    """Read an upload into memory, refusing anything over ``limit``.

    Reading in chunks means an oversized body is rejected as soon as the limit
    is passed, rather than after the whole file has been buffered.

    Args:
        file: The uploaded file.
        limit: Largest number of bytes to accept.

    Returns:
        The file's content.

    Raises:
        FileTooLargeError: If the upload exceeds the limit.
    """
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(UPLOAD_CHUNK_SIZE):
        total += len(chunk)
        if total > limit:
            await file.close()
            raise FileTooLargeError(
                f"The image must be at most {round(limit / (1024 * 1024), 2)} MB.",
                details={"max_size_bytes": limit},
            )
        chunks.append(chunk)

    await file.close()
    return b"".join(chunks)
