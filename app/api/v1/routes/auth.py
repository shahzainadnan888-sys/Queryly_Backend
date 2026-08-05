"""Authentication endpoints: registration, sign-in, tokens and passwords."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, status

from app.common.enums import ActivityType, EmailType, NotificationType, OtpPurpose
from app.core.constants import Tags
from app.core.dependencies import (
    ActiveUserDep,
    ActivityServiceDep,
    AuthServiceDep,
    ClientIPDep,
    CredentialServiceDep,
    CurrentUserDep,
    DeviceServiceDep,
    NotificationServiceDep,
    TokenPayloadDep,
    UserAgentDep,
    UserRepositoryDep,
    VerificationServiceDep,
)
from app.schemas.auth import (
    AuthenticatedResponse,
    ChangePasswordRequest,
    CurrentUserResponse,
    EmailVerificationIssued,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    OperationResult,
    PasswordChangeResult,
    PasswordResetIssued,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    SessionResponse,
    TokenResponse,
    VerifyEmailRequest,
)
from app.schemas.email import OtpIssued, OtpVerifyRequest
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.services.email_dispatcher import Recipient
from app.services.email_dispatcher import queue as queue_email
from app.utils.datetime_utils import utc_now
from app.utils.response import success_response
from app.utils.strings import mask_email

router = APIRouter(prefix="/auth", tags=[Tags.AUTH.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_CONFLICT: ResponseSpec = {status.HTTP_409_CONFLICT: {"model": ErrorResponse}}
_FORBIDDEN: ResponseSpec = {status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}}
_TOO_MANY: ResponseSpec = {status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse}}
_BAD_REQUEST: ResponseSpec = {status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse}}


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
    payload: RegisterRequest,
    auth: AuthServiceDep,
    users: UserRepositoryDep,
    verification: VerificationServiceDep,
    background: BackgroundTasks,
    user_agent: UserAgentDep,
) -> APIResponse[AuthenticatedResponse]:
    """Create an account, sign it in and send its verification code."""
    result = await auth.register(payload, user_agent=user_agent)

    # Already in the session's identity map, so this is a lookup rather than a
    # round trip. The service returns the wire representation; the code has to
    # be issued against the record.
    user = await users.get(result.user.id)
    if user is not None:
        issued = await verification.issue_verification_code(user)
        queue_email(
            background,
            EmailType.VERIFICATION_OTP,
            Recipient(email=issued.email, name=user.first_name, user_id=user.id),
            code=issued.code,
        )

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
async def login(
    payload: LoginRequest,
    auth: AuthServiceDep,
    devices: DeviceServiceDep,
    background: BackgroundTasks,
    user_agent: UserAgentDep,
    client_ip: ClientIPDep,
) -> APIResponse[AuthenticatedResponse]:
    """Verify credentials, return a token pair and flag an unfamiliar device."""
    result = await auth.login(payload, user_agent=user_agent)

    # Only an unrecognised device raises an alert. One on every sign-in trains
    # people to ignore the alert, which is worse than not sending it.
    info, known = await devices.inspect(
        user_id=result.user.id, user_agent=user_agent, ip_address=client_ip
    )
    if not known:
        queue_email(
            background,
            EmailType.LOGIN_ALERT,
            Recipient(email=result.user.email, name=result.user.full_name, user_id=result.user.id),
            login_time=utc_now().strftime("%d %B %Y at %H:%M UTC"),
            browser=info.browser,
            operating_system=info.operating_system,
            location=None,
            ip_address=info.ip_address,
        )

    return success_response(result, message="Signed in successfully.")


@router.post(
    "/refresh",
    response_model=APIResponse[TokenResponse],
    summary="Refresh the token pair",
    description=(
        "Exchanges a refresh token for a new pair. The presented token is "
        "revoked as part of the exchange, so each refresh token works once.\n\n"
        "Rotation is settled against the stored session, not the cache, so a "
        "replayed token is refused for its whole lifetime and a cache flush "
        "cannot resurrect a session that was signed out."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def refresh(
    payload: RefreshTokenRequest, auth: AuthServiceDep, user_agent: UserAgentDep
) -> APIResponse[TokenResponse]:
    """Rotate a refresh token into a new pair."""
    result = await auth.refresh(payload.refresh_token, user_agent=user_agent)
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
    payload: ForgotPasswordRequest, auth: AuthServiceDep, background: BackgroundTasks
) -> APIResponse[PasswordResetIssued]:
    """Issue a password-reset token when the address is registered."""
    result = await auth.forgot_password(payload, tasks=background)
    return success_response(
        result, message="If the address is registered, a reset link has been sent."
    )


@router.post(
    "/reset-password",
    response_model=APIResponse[PasswordChangeResult],
    summary="Reset a password",
    description=(
        "Completes a password reset using the token from `/forgot-password`.\n\n"
        "The token is single-use and expires after 30 minutes; issuing a new "
        "one invalidates any outstanding token for the same account, so a "
        "mailbox holding several reset emails has exactly one that works.\n\n"
        "**Every session is ended.** Whoever prompted the reset may be holding "
        "a live refresh token, and ending them all is the point of resetting "
        "rather than merely changing. `sessions_revoked` reports how many."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def reset_password(
    payload: ResetPasswordRequest, auth: AuthServiceDep
) -> APIResponse[PasswordChangeResult]:
    """Set a new password using a reset token."""
    revoked = await auth.reset_password(payload)
    return success_response(
        PasswordChangeResult(
            detail="Password reset successfully. Sign in again on your other devices.",
            sessions_revoked=revoked,
        ),
        message="Password reset successfully.",
    )


@router.post(
    "/change-password",
    response_model=APIResponse[PasswordChangeResult],
    summary="Change the current password",
    description=(
        "Replaces the password of the signed-in account after verifying the "
        "current one.\n\n"
        "**Every other session is ended.** If the password was changed because "
        "it was compromised, leaving the attacker's refresh token working "
        "would defeat the point. The caller's own access token keeps working "
        "until it expires; their refresh token does not, so the client should "
        "sign in again or keep the pair it already holds."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def change_password(
    payload: ChangePasswordRequest,
    auth: AuthServiceDep,
    user: ActiveUserDep,
    notifications: NotificationServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
) -> APIResponse[PasswordChangeResult]:
    """Replace the authenticated account's password."""
    revoked = await auth.change_password(user, payload)
    background.add_task(
        notifications.notify,
        user_id=user.id,
        type=NotificationType.PASSWORD_CHANGED,
        title="Password changed",
        message=(
            "Your password was changed and other devices were signed out. "
            "If this was not you, reset it immediately."
        ),
        action_url="/settings/security",
    )
    background.add_task(
        activity.record,
        user_id=user.id,
        activity_type=ActivityType.PASSWORD_CHANGED,
        title="Changed password",
        metadata={"sessions_revoked": revoked},
    )
    return success_response(
        PasswordChangeResult(
            detail="Password changed successfully. Other devices have been signed out.",
            sessions_revoked=revoked,
        ),
        message="Password changed successfully.",
    )


# ----------------------------------------------------------------------
# Email verification
# ----------------------------------------------------------------------
@router.post(
    "/verify-email/request",
    response_model=APIResponse[EmailVerificationIssued],
    summary="Request an email-verification link",
    description=(
        "Sends a single-use link confirming the signed-in account's email "
        "address. Any link already outstanding is invalidated, so only the "
        "newest works.\n\n"
        "No mail transport is wired up yet: the link is written to the "
        "application log, and outside production the token is also returned as "
        "`verification_token` so the flow can be completed locally.\n\n"
        "An address that is already confirmed returns `already_verified: true` "
        "and sends nothing."
    ),
    responses=_UNAUTHORIZED,
)
async def request_email_verification(
    user: ActiveUserDep,
    auth: AuthServiceDep,
    verification: VerificationServiceDep,
    background: BackgroundTasks,
) -> APIResponse[EmailVerificationIssued]:
    """Send the caller a verification code, with a link alongside it."""
    result, token = await auth.request_email_verification(user)

    if not result.already_verified:
        # Rate limiting lives on the code issuer, and applies to the link as
        # well because both arrive in the same message: the resource being
        # protected is somebody's inbox, not either mechanism.
        issued = await verification.issue_verification_code(user)
        queue_email(
            background,
            EmailType.VERIFICATION_OTP,
            Recipient(email=issued.email, name=user.first_name, user_id=user.id),
            code=issued.code,
            verify_url=(
                f"{auth.settings.FRONTEND_URL}/verify-email?token={token}" if token else None
            ),
        )

    return success_response(
        result,
        message=(
            "Your address is already confirmed."
            if result.already_verified
            else "A verification code has been sent."
        ),
    )


@router.post(
    "/verify-email",
    response_model=APIResponse[CurrentUserResponse],
    summary="Confirm an email address",
    description=(
        "Completes verification using the token from the link. The token is "
        "single-use and expires after 48 hours.\n\n"
        "The address is recorded on the link when it is issued, so a link sent "
        "to an old address cannot confirm a new one — change your email and "
        "the outstanding link stops working.\n\n"
        "This endpoint is **public**: the link is followed from an email "
        "client, which carries no access token."
    ),
    responses=_UNAUTHORIZED | _FORBIDDEN,
)
async def verify_email(
    payload: VerifyEmailRequest, auth: AuthServiceDep, background: BackgroundTasks
) -> APIResponse[CurrentUserResponse]:
    """Confirm an email address from a mailed token."""
    user = await auth.verify_email(payload.token)
    queue_email(
        background,
        EmailType.WELCOME,
        Recipient(email=user.email, name=user.first_name, user_id=user.id),
    )
    return success_response(
        CurrentUserResponse.model_validate(user), message="Email address confirmed."
    )


@router.post(
    "/verify-email/confirm",
    response_model=APIResponse[CurrentUserResponse],
    summary="Confirm an email address with a code",
    description=(
        "Completes verification using the six-digit code from the email, for "
        "clients that would rather have the user type a code than follow a "
        "link — the usual case when somebody signs up on a laptop and reads "
        "their mail on a phone.\n\n"
        "The code expires after 10 minutes and is spent on first use. Five "
        "wrong guesses burn it, and the remaining allowance is reported as "
        "`attempts_remaining` so a client can warn before the last one.\n\n"
        "Unlike `/auth/verify-email` this is **authenticated**: the code is "
        "short enough to be guessable, so it is only accepted from the account "
        "it was issued to."
    ),
    responses=_UNAUTHORIZED | _BAD_REQUEST,
)
async def confirm_email_verification(
    payload: OtpVerifyRequest,
    user: ActiveUserDep,
    verification: VerificationServiceDep,
    background: BackgroundTasks,
) -> APIResponse[CurrentUserResponse]:
    """Confirm an email address from a mailed code."""
    confirmed = await verification.confirm_verification(user, payload.code)
    queue_email(
        background,
        EmailType.WELCOME,
        Recipient(email=confirmed.email, name=confirmed.first_name, user_id=confirmed.id),
    )
    return success_response(
        CurrentUserResponse.model_validate(confirmed), message="Email address confirmed."
    )


@router.post(
    "/verify-email/resend",
    response_model=APIResponse[OtpIssued],
    summary="Resend the verification code",
    description=(
        "Issues a fresh verification code and invalidates any code already "
        "outstanding, so a mailbox holding three codes has exactly one that "
        "works.\n\n"
        "Two limits apply, and they are deliberately kept in different places. "
        "A **60-second cooldown** between requests lives in Redis. An "
        "**hourly cap** is counted in the database, so it survives a cache "
        "flush — the limit that actually protects somebody's inbox must not be "
        "clearable by restarting Redis. Either returns 429, the cooldown with "
        "a `Retry-After` header.\n\n"
        "The code is never in the response, in any environment."
    ),
    responses=_UNAUTHORIZED | _TOO_MANY | {status.HTTP_409_CONFLICT: {"model": ErrorResponse}},
)
async def resend_verification_code(
    user: ActiveUserDep,
    verification: VerificationServiceDep,
    background: BackgroundTasks,
) -> APIResponse[OtpIssued]:
    """Issue and send a fresh verification code."""
    issued = await verification.issue_verification_code(user)
    queue_email(
        background,
        EmailType.VERIFICATION_OTP,
        Recipient(email=issued.email, name=user.first_name, user_id=user.id),
        code=issued.code,
    )
    return success_response(
        OtpIssued(
            email=mask_email(issued.email),
            purpose=OtpPurpose.EMAIL_VERIFICATION,
            expires_in=issued.expires_in,
            resend_after=issued.resend_after,
        ),
        message="A new verification code has been sent.",
    )


# ----------------------------------------------------------------------
# Sessions
# ----------------------------------------------------------------------
@router.get(
    "/sessions",
    response_model=APIResponse[list[SessionResponse]],
    summary="List my sessions",
    description=(
        "Returns the signed-in user's live sessions, newest first — one per "
        "refresh token that has not been rotated, revoked or expired.\n\n"
        "A session a user does not recognise is a signal their password should "
        "be changed, which ends all of them."
    ),
    responses=_UNAUTHORIZED,
)
async def list_sessions(
    user: ActiveUserDep, credentials: CredentialServiceDep
) -> APIResponse[list[SessionResponse]]:
    """Return the caller's live sessions."""
    sessions = await credentials.active_sessions(user.id)
    return success_response(
        [SessionResponse.model_validate(session) for session in sessions],
        message="Sessions retrieved.",
    )


@router.post(
    "/sessions/revoke-all",
    response_model=APIResponse[PasswordChangeResult],
    summary="Sign out everywhere",
    description=(
        "Ends every session the signed-in user holds, including the current "
        "one. Use this when a device is lost or a session looks unfamiliar."
    ),
    responses=_UNAUTHORIZED,
)
async def revoke_all_sessions(
    user: ActiveUserDep, auth: AuthServiceDep
) -> APIResponse[PasswordChangeResult]:
    """End every session the caller holds."""
    revoked = await auth.logout_everywhere(user)
    return success_response(
        PasswordChangeResult(detail="Signed out everywhere.", sessions_revoked=revoked),
        message="Signed out everywhere.",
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
