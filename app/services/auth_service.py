"""Authentication and account-credential flows.

The service owns the rules; it delegates persistence to
:class:`~app.repositories.user_repository.UserRepository`, hashing to
:mod:`app.core.password` and token lifecycle to
:class:`~app.services.token_service.TokenService`.
"""

from __future__ import annotations

import uuid

from app.core.config import Settings
from app.core.exceptions import (
    InactiveUserError,
    InvalidCredentialsError,
    InvalidTokenError,
    UserAlreadyExistsError,
    UserNotFoundError,
)
from app.core.password import (
    hash_password,
    needs_rehash,
    validate_password_strength,
    verify_password,
)
from app.core.tokens import TokenPayload
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    AuthenticatedResponse,
    ChangePasswordRequest,
    CurrentUserResponse,
    ForgotPasswordRequest,
    LoginRequest,
    PasswordResetIssued,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
)
from app.services.base import BaseService
from app.services.token_service import TokenPair, TokenService


class AuthService(BaseService):
    """Registration, sign-in, token rotation and password management."""

    def __init__(
        self,
        *,
        users: UserRepository,
        tokens: TokenService,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to its collaborators.

        Args:
            users: Repository owning account persistence.
            tokens: Service issuing and revoking tokens.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=users.session, config=config)
        self.users = users
        self.tokens = tokens

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------
    async def register(self, payload: RegisterRequest) -> AuthenticatedResponse:
        """Create an account and sign the new user in.

        Args:
            payload: Validated registration request.

        Returns:
            A token pair together with the created account.

        Raises:
            UserAlreadyExistsError: If the email or username is taken.
            WeakPasswordError: If the password fails the strength policy.
        """
        email = payload.email.strip().lower()
        username = payload.username.strip()

        if await self.users.email_exists(email):
            self.log.info("Rejected registration: email already registered")
            raise UserAlreadyExistsError("An account with this email address already exists.")
        if await self.users.username_exists(username):
            self.log.info("Rejected registration: username already taken")
            raise UserAlreadyExistsError("This username is already taken.")

        validate_password_strength(payload.password.get_secret_value())

        user = await self.users.create(
            email=email,
            username=username,
            full_name=payload.full_name,
            hashed_password=hash_password(payload.password.get_secret_value()),
        )
        self.log.info("Registered account {}", user.id)

        return self._authenticated_response(user, self.tokens.issue_pair(user.id))

    # ------------------------------------------------------------------
    # Sign-in
    # ------------------------------------------------------------------
    async def login(self, payload: LoginRequest) -> AuthenticatedResponse:
        """Verify credentials and issue a token pair.

        The password is verified even when no account matches, so a caller
        cannot tell a wrong password from an unknown address by timing the
        response or reading the error.

        Args:
            payload: Validated sign-in request.

        Returns:
            A token pair together with the signed-in account.

        Raises:
            InvalidCredentialsError: If the identifier or password is wrong.
            InactiveUserError: If the account has been deactivated.
        """
        identifier = payload.email.strip()
        user = await self.users.get_by_identifier(identifier)
        matched = verify_password(
            payload.password.get_secret_value(), user.hashed_password if user else None
        )

        if user is None or not matched:
            self.log.info("Failed sign-in attempt")
            raise InvalidCredentialsError()
        if not user.is_active:
            self.log.info("Rejected sign-in for inactive account {}", user.id)
            raise InactiveUserError()

        if needs_rehash(user.hashed_password):
            await self.users.update_password(
                user, hash_password(payload.password.get_secret_value())
            )
            self.log.info("Upgraded the password digest of account {}", user.id)

        await self.users.mark_logged_in(user)
        self.log.info("Signed in account {}", user.id)

        return self._authenticated_response(user, self.tokens.issue_pair(user.id))

    # ------------------------------------------------------------------
    # Token lifecycle
    # ------------------------------------------------------------------
    async def refresh(self, refresh_token: str) -> TokenResponse:
        """Exchange a refresh token for a new pair, rotating the old one.

        The presented refresh token is revoked as part of the exchange, so a
        stolen token stops working the moment the legitimate holder refreshes.

        Args:
            refresh_token: Encoded refresh token.

        Returns:
            The newly issued pair.

        Raises:
            InvalidTokenError: If the token is malformed or of the wrong type.
            ExpiredTokenError: If the token has expired.
            RevokedTokenError: If the token was already rotated or revoked.
            InactiveUserError: If the account has since been deactivated.
        """
        payload = await self.tokens.verify_refresh_token(refresh_token)
        user = await self.users.get(payload.user_id)

        if user is None:
            self.log.warning("Refresh presented for a deleted account {}", payload.subject)
            raise InvalidTokenError("The account this token belongs to no longer exists.")
        if not user.is_active:
            raise InactiveUserError()

        await self.tokens.revoke(payload)
        pair = self.tokens.issue_pair(user.id)
        self.log.info("Rotated the refresh token of account {}", user.id)

        return self._token_response(pair)

    async def logout(
        self, *, access_payload: TokenPayload | None, refresh_token: str | None
    ) -> None:
        """Revoke the caller's tokens.

        Sign-out is best-effort by design: a refresh token that is already
        expired, invalid or unverifiable must not turn signing out into an
        error, so only well-formed tokens are revoked and the rest are ignored.

        Args:
            access_payload: Claims of the access token that authorised the call.
            refresh_token: Refresh token to revoke alongside it, if supplied.
        """
        refresh_payload: TokenPayload | None = None
        if refresh_token:
            try:
                refresh_payload = await self.tokens.verify_refresh_token(refresh_token)
            except Exception as exc:
                self.log.info(
                    "Ignoring an unusable refresh token on sign-out: {}", type(exc).__name__
                )

        await self.tokens.revoke_pair(access_payload, refresh_payload)
        if access_payload is not None:
            self.log.info("Signed out account {}", access_payload.subject)

    # ------------------------------------------------------------------
    # Passwords
    # ------------------------------------------------------------------
    async def change_password(self, user: User, payload: ChangePasswordRequest) -> None:
        """Replace the password of an authenticated account.

        Args:
            user: The authenticated account.
            payload: Validated change request.

        Raises:
            InvalidCredentialsError: If the current password is wrong.
            WeakPasswordError: If the new password fails the strength policy.
        """
        if not verify_password(payload.current_password.get_secret_value(), user.hashed_password):
            self.log.info("Rejected password change for account {}: wrong password", user.id)
            raise InvalidCredentialsError("The current password is incorrect.")

        new_password = payload.new_password.get_secret_value()
        validate_password_strength(new_password)

        await self.users.update_password(user, hash_password(new_password))
        self.log.info("Changed the password of account {}", user.id)

    async def forgot_password(self, payload: ForgotPasswordRequest) -> PasswordResetIssued:
        """Issue a password-reset token for a registered address.

        The response is identical whether or not the address is registered, so
        the endpoint cannot be used to enumerate accounts. Outside production
        the token is returned in the body, because no mail transport is wired
        up yet; in production it is withheld.

        Args:
            payload: Validated reset request.

        Returns:
            The (account-agnostic) outcome of the request.
        """
        user = await self.users.get_by_email(payload.email)
        reset_token: str | None = None

        if user is not None and user.is_active:
            token, token_payload = self.tokens.issue_reset_token(user.id)
            await self.tokens.register_reset_token(token_payload)
            reset_token = token
            self.log.info("Issued a password-reset token for account {}", user.id)
        else:
            self.log.info("Password reset requested for an unknown or inactive address")

        return PasswordResetIssued(
            email_sent=True,
            expires_in=self.settings.reset_token_ttl_seconds,
            reset_token=None if self.settings.is_production else reset_token,
        )

    async def reset_password(self, payload: ResetPasswordRequest) -> None:
        """Complete a password reset and end every existing session.

        Args:
            payload: Validated reset request.

        Raises:
            InvalidTokenError: If the token is malformed or of the wrong type.
            ExpiredTokenError: If the token has expired.
            RevokedTokenError: If the token was already used.
            UserNotFoundError: If the account no longer exists.
            InactiveUserError: If the account has been deactivated.
            WeakPasswordError: If the new password fails the strength policy.
        """
        token_payload = await self.tokens.consume_reset_token(payload.token)
        user = await self.users.get(token_payload.user_id)

        if user is None:
            raise UserNotFoundError()
        if not user.is_active:
            raise InactiveUserError()

        new_password = payload.new_password.get_secret_value()
        validate_password_strength(new_password)

        await self.users.update_password(user, hash_password(new_password))
        self.log.info("Reset the password of account {}", user.id)

    # ------------------------------------------------------------------
    # Lookups
    # ------------------------------------------------------------------
    async def get_active_user(self, user_id: uuid.UUID) -> User:
        """Return an active account by identifier.

        Args:
            user_id: Account to load.

        Returns:
            The account.

        Raises:
            UserNotFoundError: If no such account exists.
            InactiveUserError: If the account has been deactivated.
        """
        user = await self.users.get(user_id)
        if user is None:
            raise UserNotFoundError()
        if not user.is_active:
            raise InactiveUserError()
        return user

    # ------------------------------------------------------------------
    # Presentation
    # ------------------------------------------------------------------
    def _token_response(self, pair: TokenPair) -> TokenResponse:
        """Build the wire representation of a token pair."""
        return TokenResponse(
            access_token=pair.access_token,
            refresh_token=pair.refresh_token,
            expires_in=self.settings.access_token_ttl_seconds,
            refresh_expires_in=self.settings.refresh_token_ttl_seconds,
        )

    def _authenticated_response(self, user: User, pair: TokenPair) -> AuthenticatedResponse:
        """Build the wire representation of a token pair plus its account."""
        return AuthenticatedResponse(
            **self._token_response(pair).model_dump(),
            user=CurrentUserResponse.model_validate(user),
        )


__all__ = ["AuthService"]
