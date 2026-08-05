"""Authentication and account-credential flows.

The service owns the rules; it delegates persistence to
:class:`~app.repositories.user_repository.UserRepository`, hashing to
:mod:`app.core.password` and token lifecycle to
:class:`~app.services.token_service.TokenService`.
"""

from __future__ import annotations

import uuid

from app.core.config import Settings
from app.core.constants import PASSWORD_RESET_TTL_MINUTES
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
    EmailVerificationIssued,
    ForgotPasswordRequest,
    LoginRequest,
    PasswordResetIssued,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
)
from app.services.base import BaseService
from app.services.credential_service import CredentialService, IssuedLink
from app.services.token_service import TokenPair, TokenService


class AuthService(BaseService):
    """Registration, sign-in, token rotation and password management."""

    def __init__(
        self,
        *,
        users: UserRepository,
        tokens: TokenService,
        credentials: CredentialService,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to its collaborators.

        Args:
            users: Repository owning account persistence.
            tokens: Service minting and deny-listing JWTs.
            credentials: Service owning the durable record of every long-lived
                credential. Signing state lives in the JWT; *revocation* state
                lives here, because it has to outlive a cache flush.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=users.session, config=config)
        self.users = users
        self.tokens = tokens
        self.credentials = credentials

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------
    async def register(
        self, payload: RegisterRequest, *, user_agent: str | None = None
    ) -> AuthenticatedResponse:
        """Create an account and sign the new user in.

        Args:
            payload: Validated registration request.
            user_agent: Client that registered, recorded against the session.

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

        return await self._start_session(user, user_agent=user_agent)

    # ------------------------------------------------------------------
    # Sign-in
    # ------------------------------------------------------------------
    async def login(
        self, payload: LoginRequest, *, user_agent: str | None = None
    ) -> AuthenticatedResponse:
        """Verify credentials and issue a token pair.

        The password is verified even when no account matches, so a caller
        cannot tell a wrong password from an unknown address by timing the
        response or reading the error.

        Args:
            payload: Validated sign-in request.
            user_agent: Client that signed in, recorded against the session.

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

        return await self._start_session(user, user_agent=user_agent)

    # ------------------------------------------------------------------
    # Token lifecycle
    # ------------------------------------------------------------------
    async def refresh(self, refresh_token: str, *, user_agent: str | None = None) -> TokenResponse:
        """Exchange a refresh token for a new pair, rotating the old one.

        The presented refresh token is spent as part of the exchange, so a
        stolen token stops working the moment the legitimate holder refreshes.
        Rotation is settled against the **database** row, not the cache: a
        cache flush must not silently resurrect a session someone signed out
        of, and a replay must stay detectable for the whole life of the token.

        Args:
            refresh_token: Encoded refresh token.
            user_agent: Client refreshing, recorded against the new session.

        Returns:
            The newly issued pair.

        Raises:
            InvalidTokenError: If the token is malformed, of the wrong type, or
                names no recorded session.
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

        # Spend the session row first: if this raises, nothing has been issued
        # and the replay is refused without minting a usable pair.
        await self.credentials.rotate_refresh_token(refresh_token)
        await self.tokens.revoke(payload)

        pair = await self._issue_pair(user, user_agent=user_agent)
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
            # The session row is ended whatever the JWT says. A token past its
            # expiry still has a row, and leaving that row live would let it
            # appear in the caller's session list after they signed out.
            await self.credentials.revoke_refresh_token(refresh_token)
            try:
                refresh_payload = await self.tokens.verify_refresh_token(refresh_token)
            except Exception as exc:
                self.log.info(
                    "Ignoring an unusable refresh token on sign-out: {}", type(exc).__name__
                )

        await self.tokens.revoke_pair(access_payload, refresh_payload)
        if access_payload is not None:
            self.log.info("Signed out account {}", access_payload.subject)

    async def logout_everywhere(self, user: User) -> int:
        """End every session an account holds.

        Args:
            user: Account whose sessions end.

        Returns:
            The number of sessions revoked.
        """
        return await self.credentials.revoke_all_sessions(user.id)

    # ------------------------------------------------------------------
    # Passwords
    # ------------------------------------------------------------------
    async def change_password(self, user: User, payload: ChangePasswordRequest) -> int:
        """Replace the password of an authenticated account.

        Every other session is ended. If the password was changed because it
        was compromised, leaving the attacker's refresh token working would
        defeat the point of changing it.

        Args:
            user: The authenticated account.
            payload: Validated change request.

        Returns:
            The number of sessions revoked, so the caller can tell the user
            they have been signed out elsewhere.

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
        revoked = await self.credentials.revoke_all_sessions(user.id)
        self.log.info("Changed the password of account {}", user.id)
        return revoked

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
        link: IssuedLink | None = None

        if user is not None and user.is_active:
            link = await self.credentials.issue_password_reset(user.id)
            self._deliver(
                to=user.email,
                subject="Reset your Queryly password",
                url=f"{self.settings.FRONTEND_URL}/reset-password?token={link.token}",
            )
        else:
            self.log.info("Password reset requested for an unknown or inactive address")

        return PasswordResetIssued(
            email_sent=True,
            expires_in=link.expires_in if link else PASSWORD_RESET_TTL_MINUTES * 60,
            reset_token=None if self.settings.is_production else (link.token if link else None),
        )

    async def reset_password(self, payload: ResetPasswordRequest) -> int:
        """Complete a password reset and end every existing session.

        Args:
            payload: Validated reset request.

        Returns:
            The number of sessions revoked.

        Raises:
            InvalidTokenError: If the link was never issued.
            RevokedTokenError: If the link was already used or has expired.
            UserNotFoundError: If the account no longer exists.
            InactiveUserError: If the account has been deactivated.
            WeakPasswordError: If the new password fails the strength policy.
        """
        row = await self.credentials.consume_password_reset(payload.token)
        user = await self.users.get(row.user_id)

        if user is None:
            raise UserNotFoundError()
        if not user.is_active:
            raise InactiveUserError()

        new_password = payload.new_password.get_secret_value()
        validate_password_strength(new_password)

        await self.users.update_password(user, hash_password(new_password))
        # Whoever prompted the reset may hold a live session. Ending them all
        # is the whole point of resetting rather than merely changing.
        revoked = await self.credentials.revoke_all_sessions(user.id)
        self.log.info("Reset the password of account {}", user.id)
        return revoked

    # ------------------------------------------------------------------
    # Email verification
    # ------------------------------------------------------------------
    async def request_email_verification(self, user: User) -> EmailVerificationIssued:
        """Issue a link confirming the account's email address.

        Args:
            user: Account to confirm.

        Returns:
            The outcome, carrying the raw token outside production.
        """
        if user.is_verified:
            return EmailVerificationIssued(
                email_sent=False,
                already_verified=True,
                expires_in=0,
                verification_token=None,
            )

        link = await self.credentials.issue_email_verification(user_id=user.id, email=user.email)
        self._deliver(
            to=user.email,
            subject="Confirm your Queryly email address",
            url=f"{self.settings.FRONTEND_URL}/verify-email?token={link.token}",
        )
        return EmailVerificationIssued(
            email_sent=True,
            already_verified=False,
            expires_in=link.expires_in,
            verification_token=None if self.settings.is_production else link.token,
        )

    async def verify_email(self, token: str) -> User:
        """Confirm an email address from a mailed link.

        Args:
            token: The raw token from the link.

        Returns:
            The account, now verified.

        Raises:
            InvalidTokenError: If the link was never issued, or the address it
                confirms is no longer the account's.
            RevokedTokenError: If the link was already used or has expired.
            UserNotFoundError: If the account no longer exists.
        """
        row = await self.credentials.consume_email_verification(token)
        user = await self.users.get(row.user_id)

        if user is None:
            raise UserNotFoundError()
        if user.email.strip().lower() != row.email:
            # The address changed after the link was sent. Confirming the old
            # one must not mark the new one as verified.
            self.log.info("Verification link for a superseded address on account {}", user.id)
            raise InvalidTokenError(
                "This link confirms an address that is no longer on the account. Request a new one."
            )

        await self.users.set_verified(user, verified=True)
        self.log.info("Verified the email address of account {}", user.id)
        return user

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
    # Sessions
    # ------------------------------------------------------------------
    async def _issue_pair(self, user: User, *, user_agent: str | None) -> TokenPair:
        """Mint a token pair and record the refresh half as a live session.

        Args:
            user: Account the tokens are for.
            user_agent: Client the session belongs to.

        Returns:
            The minted pair.
        """
        pair = self.tokens.issue_pair(user.id)
        await self.credentials.record_refresh_token(
            user_id=user.id,
            token=pair.refresh_token,
            expires_at=pair.refresh_payload.expires_at,
            user_agent=user_agent,
        )
        return pair

    async def _start_session(self, user: User, *, user_agent: str | None) -> AuthenticatedResponse:
        """Issue a recorded pair and render it with the account.

        Args:
            user: Account signing in.
            user_agent: Client the session belongs to.

        Returns:
            The token pair together with the account.
        """
        pair = await self._issue_pair(user, user_agent=user_agent)
        return self._authenticated_response(user, pair)

    # ------------------------------------------------------------------
    # Mail
    # ------------------------------------------------------------------
    def _deliver(self, *, to: str, subject: str, url: str) -> None:
        """Stand in for sending an email.

        No transport is wired up yet, so the link is logged instead. It is
        logged at ``INFO`` deliberately: in development the log *is* the inbox,
        and a reset flow that cannot be completed locally does not get tested.

        Production withholds the token from the API response, so the log is the
        only place it appears — which is also why this must be replaced by a
        real transport before the service handles anyone's real address.

        Args:
            to: Recipient address.
            subject: Subject line.
            url: The link the message carries.
        """
        self.log.info("[mock email] to={} subject={!r} link={}", to, subject, url)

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
