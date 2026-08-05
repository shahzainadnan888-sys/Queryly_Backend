"""Authentication endpoints: registration, sign-in, tokens and passwords."""

from __future__ import annotations

from fastapi import APIRouter, status

from app.core.constants import Tags
from app.core.dependencies import (
    ActiveUserDep,
    AuthServiceDep,
    CurrentUserDep,
    TokenPayloadDep,
)
from app.schemas.auth import (
    AuthenticatedResponse,
    ChangePasswordRequest,
    CurrentUserResponse,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    OperationResult,
    PasswordResetIssued,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
)
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.utils.response import success_response

router = APIRouter(prefix="/auth", tags=[Tags.AUTH.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_CONFLICT: ResponseSpec = {status.HTTP_409_CONFLICT: {"model": ErrorResponse}}
_FORBIDDEN: ResponseSpec = {status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}}


@router.post(
    "/register",
    response_model=APIResponse[AuthenticatedResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Register an account",
    description=(
        "Creates an account and signs the new user in.\n\n"
        "The email address and username must both be unused, and the password "
        "must be at least 8 characters long and contain an uppercase letter, a "
        "lowercase letter, a number and a special character."
    ),
    responses=_CONFLICT | {status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse}},
)
async def register(
    payload: RegisterRequest, auth: AuthServiceDep
) -> APIResponse[AuthenticatedResponse]:
    """Create an account and return a token pair for it."""
    result = await auth.register(payload)
    return success_response(result, message="Account created successfully.")


@router.post(
    "/login",
    response_model=APIResponse[AuthenticatedResponse],
    summary="Sign in",
    description=(
        "Verifies credentials and returns an access/refresh pair.\n\n"
        "The `email` field also accepts a username. Failures are reported "
        "identically whether the account is unknown or the password is wrong."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def login(payload: LoginRequest, auth: AuthServiceDep) -> APIResponse[AuthenticatedResponse]:
    """Verify credentials and return a token pair."""
    result = await auth.login(payload)
    return success_response(result, message="Signed in successfully.")


@router.post(
    "/refresh",
    response_model=APIResponse[TokenResponse],
    summary="Refresh the token pair",
    description=(
        "Exchanges a refresh token for a new pair. The presented token is "
        "revoked as part of the exchange, so each refresh token works once."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def refresh(payload: RefreshTokenRequest, auth: AuthServiceDep) -> APIResponse[TokenResponse]:
    """Rotate a refresh token into a new pair."""
    result = await auth.refresh(payload.refresh_token)
    return success_response(result, message="Token refreshed successfully.")


@router.post(
    "/logout",
    response_model=APIResponse[OperationResult],
    summary="Sign out",
    description=(
        "Revokes the access token used to authorise the call, and the refresh "
        "token when one is supplied. Both stop working immediately."
    ),
    responses=_UNAUTHORIZED,
)
async def logout(
    payload: LogoutRequest,
    auth: AuthServiceDep,
    token: TokenPayloadDep,
) -> APIResponse[OperationResult]:
    """Revoke the caller's tokens."""
    await auth.logout(access_payload=token, refresh_token=payload.refresh_token)
    return success_response(
        OperationResult(detail="Signed out successfully."), message="Signed out successfully."
    )


@router.post(
    "/forgot-password",
    response_model=APIResponse[PasswordResetIssued],
    summary="Request a password reset",
    description=(
        "Issues a single-use reset token for a registered address.\n\n"
        "The response is identical whether or not the address exists, so this "
        "endpoint cannot be used to discover accounts. Outside production the "
        "token is included in the response body, since no mail transport is "
        "configured yet."
    ),
)
async def forgot_password(
    payload: ForgotPasswordRequest, auth: AuthServiceDep
) -> APIResponse[PasswordResetIssued]:
    """Issue a password-reset token when the address is registered."""
    result = await auth.forgot_password(payload)
    return success_response(
        result, message="If the address is registered, a reset link has been sent."
    )


@router.post(
    "/reset-password",
    response_model=APIResponse[OperationResult],
    summary="Reset a password",
    description=(
        "Completes a password reset using the token from `/forgot-password`. "
        "The token is single-use and expires; issuing a new one invalidates any "
        "outstanding token for the same account."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def reset_password(
    payload: ResetPasswordRequest, auth: AuthServiceDep
) -> APIResponse[OperationResult]:
    """Set a new password using a reset token."""
    await auth.reset_password(payload)
    return success_response(
        OperationResult(detail="Password reset successfully."),
        message="Password reset successfully.",
    )


@router.post(
    "/change-password",
    response_model=APIResponse[OperationResult],
    summary="Change the current password",
    description="Replaces the password of the signed-in account after verifying the current one.",
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def change_password(
    payload: ChangePasswordRequest,
    auth: AuthServiceDep,
    user: ActiveUserDep,
) -> APIResponse[OperationResult]:
    """Replace the authenticated account's password."""
    await auth.change_password(user, payload)
    return success_response(
        OperationResult(detail="Password changed successfully."),
        message="Password changed successfully.",
    )


@router.get(
    "/me",
    response_model=APIResponse[CurrentUserResponse],
    summary="Get the current user",
    description="Returns the account the access token was issued for.",
    responses=_UNAUTHORIZED,
)
async def read_current_user(user: CurrentUserDep) -> APIResponse[CurrentUserResponse]:
    """Return the authenticated account."""
    return success_response(
        CurrentUserResponse.model_validate(user), message="Current user retrieved."
    )
