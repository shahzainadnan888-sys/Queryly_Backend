"""Request and response schemas for the authentication module."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, SecretStr, model_validator

from app.common.enums import UserRole
from app.schemas.common import BaseSchema
from app.schemas.fields import Email, FullName, Password, Username

#: The OAuth 2.0 token type every bearer response declares (RFC 6750).
TOKEN_TYPE_BEARER = "bearer"  # noqa: S105


class RegisterRequest(BaseSchema):
    """Payload accepted when creating an account."""

    email: Email
    username: Username
    password: Password
    full_name: FullName | None = Field(default=None, description="Optional display name.")


class LoginRequest(BaseSchema):
    """Payload accepted when signing in.

    A username is accepted in the ``email`` field as well, so the same form
    works for both identifiers.
    """

    email: str = Field(
        min_length=3,
        max_length=320,
        description="Email address (or username) identifying the account.",
    )
    password: SecretStr = Field(min_length=1, max_length=1024, description="Clear-text password.")


class RefreshTokenRequest(BaseSchema):
    """Payload accepted when exchanging a refresh token for a new pair."""

    refresh_token: str = Field(min_length=1, description="A valid refresh token.")


class LogoutRequest(BaseSchema):
    """Payload accepted when signing out.

    The refresh token is optional: the access token carried in the
    ``Authorization`` header is always revoked, and supplying the refresh token
    additionally ends the session it belongs to.
    """

    refresh_token: str | None = Field(
        default=None, description="Refresh token to revoke alongside the access token."
    )


class ForgotPasswordRequest(BaseSchema):
    """Payload accepted when requesting a password-reset token."""

    email: Email


class ResetPasswordRequest(BaseSchema):
    """Payload accepted when completing a password reset."""

    token: str = Field(min_length=1, description="Reset token issued by `forgot-password`.")
    new_password: Password


class ChangePasswordRequest(BaseSchema):
    """Payload accepted when an authenticated user changes their password."""

    current_password: SecretStr = Field(
        min_length=1, max_length=1024, description="The password currently in use."
    )
    new_password: Password

    @model_validator(mode="after")
    def _reject_unchanged_password(self) -> Self:
        """Reject a change that would keep the same password."""
        if self.current_password.get_secret_value() == self.new_password.get_secret_value():
            raise ValueError("the new password must differ from the current one")
        return self


class CurrentUserResponse(BaseSchema):
    """The authenticated account, as returned by `/auth/me`."""

    id: UUID = Field(description="Primary identifier of the account.")
    email: str = Field(description="Email address.")
    username: str = Field(description="Public handle.")
    full_name: str | None = Field(default=None, description="Optional display name.")
    is_active: bool = Field(description="Whether the account may be used.")
    is_verified: bool = Field(description="Whether the email address has been confirmed.")
    role: UserRole = Field(description="Authorisation role of the account.")
    is_superuser: bool = Field(
        description="Whether the account holds platform-wide privileges. Derived from `role`."
    )
    onboarding_completed: bool = Field(
        description="Whether the first-run onboarding flow has been finished."
    )
    last_login: datetime | None = Field(
        default=None, description="Time of the most recent successful sign-in, in UTC."
    )
    created_at: datetime = Field(description="Account creation time in UTC.")
    updated_at: datetime = Field(description="Last modification time in UTC.")


class TokenResponse(BaseSchema):
    """A freshly issued token pair."""

    access_token: str = Field(description="Short-lived token for the `Authorization` header.")
    refresh_token: str = Field(description="Long-lived token used to obtain a new pair.")
    token_type: Literal["bearer"] = Field(
        default="bearer", description="Authorization scheme to use."
    )
    expires_in: int = Field(description="Access-token lifetime in seconds.")
    refresh_expires_in: int = Field(description="Refresh-token lifetime in seconds.")


class AuthenticatedResponse(TokenResponse):
    """A token pair together with the account it belongs to."""

    user: CurrentUserResponse = Field(description="The authenticated account.")


class PasswordResetIssued(BaseSchema):
    """Outcome of a password-reset request.

    The same body is returned whether or not the address is registered, so the
    endpoint cannot be used to discover accounts. ``reset_token`` is populated
    only outside production, where no mail transport is wired up yet.
    """

    email_sent: bool = Field(
        description="Always `true`: a reset link is sent when the address is registered."
    )
    expires_in: int = Field(description="Reset-token lifetime in seconds.")
    reset_token: str | None = Field(
        default=None,
        description="The reset token itself; returned only in non-production environments.",
    )


class EmailVerificationIssued(BaseSchema):
    """Outcome of asking for an email-verification link.

    ``verification_token`` is populated only outside production, where no mail
    transport is wired up yet.
    """

    email_sent: bool = Field(description="Whether a link was sent.")
    already_verified: bool = Field(
        description="`true` when the address was already confirmed and nothing was sent."
    )
    expires_in: int = Field(ge=0, description="Link lifetime in seconds.")
    verification_token: str | None = Field(
        default=None,
        description="The token itself; returned only in non-production environments.",
    )


class VerifyEmailRequest(BaseSchema):
    """Payload accepted when completing email verification."""

    token: str = Field(min_length=1, description="Token from the verification link.")


class PasswordChangeResult(BaseSchema):
    """Outcome of changing or resetting a password."""

    detail: str = Field(description="Human-readable description of what happened.")
    sessions_revoked: int = Field(
        ge=0,
        description=(
            "How many other sessions were ended. Changing a password signs "
            "every other device out, so a compromised refresh token stops "
            "working."
        ),
    )


class SessionResponse(BaseSchema):
    """One live sign-in session."""

    id: UUID = Field(description="Session identifier.")
    user_agent: str | None = Field(default=None, description="Client that opened it.")
    created_at: datetime = Field(description="When it was opened, in UTC.")
    expires_at: datetime = Field(description="When it expires, in UTC.")


class OperationResult(BaseSchema):
    """Result of an action that has no resource to return."""

    detail: str = Field(description="Human-readable description of what happened.")


__all__ = [
    "TOKEN_TYPE_BEARER",
    "AuthenticatedResponse",
    "ChangePasswordRequest",
    "CurrentUserResponse",
    "EmailVerificationIssued",
    "ForgotPasswordRequest",
    "LoginRequest",
    "LogoutRequest",
    "OperationResult",
    "PasswordChangeResult",
    "PasswordResetIssued",
    "RefreshTokenRequest",
    "RegisterRequest",
    "ResetPasswordRequest",
    "SessionResponse",
    "TokenResponse",
    "VerifyEmailRequest",
]
