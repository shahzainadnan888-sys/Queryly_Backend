"""Profile and account management.

The service owns the rules — uniqueness, what a profile update may touch, what
a stranger may see, when an account may be closed — and delegates persistence
to :class:`~app.repositories.user_repository.UserRepository` and file handling
to a :class:`~app.core.storage.FileStorage` backend.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.common.enums import UserRole
from app.core.config import Settings
from app.core.constants import AVATAR_FOLDER, CacheNamespace, CacheScope
from app.core.exceptions import (
    InvalidCredentialsError,
    UserAlreadyExistsError,
    UserNotFoundError,
)
from app.core.password import verify_password
from app.core.storage import FileStorage
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.schemas.pagination import Page, PaginationParams
from app.schemas.user import (
    AccountInfoResponse,
    DeleteAccountRequest,
    ProfileImageResponse,
    PublicUserResponse,
    UpdateUserRequest,
    UserResponse,
    with_picture_url,
)
from app.services.base import BaseService
from app.services.cache_service import CacheService
from app.utils.datetime_utils import utc_now
from app.utils.images import validate_image
from app.utils.serialization import model_loader


class UserService(BaseService):
    """Reads and writes the profile and account state of a user."""

    def __init__(
        self,
        *,
        users: UserRepository,
        storage: FileStorage,
        cache: CacheService | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to its collaborators.

        Args:
            users: Repository owning account persistence.
            storage: Backend holding uploaded profile pictures.
            cache: Application cache holding rendered profiles. Optional:
                without it every read goes to the database, which is correct,
                just less efficient.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=users.session, config=config)
        self.users = users
        self.storage = storage
        self.profiles = cache

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    def to_response(self, user: User) -> UserResponse:
        """Render an account as its owner (or an administrator) sees it.

        Args:
            user: Account to render.

        Returns:
            The full profile, with the picture key resolved to a URL.
        """
        return UserResponse.model_validate(
            with_picture_url(user, self.storage.url_for(user.profile_picture))
        )

    def to_public_response(self, user: User) -> PublicUserResponse:
        """Render an account as another user sees it.

        Args:
            user: Account to render.

        Returns:
            The public profile: no email address, no flags, no identifiers.
        """
        return PublicUserResponse.model_validate(
            with_picture_url(user, self.storage.url_for(user.profile_picture))
        )

    def to_account_info(self, user: User) -> AccountInfoResponse:
        """Render the account status and preferences of a user.

        Args:
            user: Account to render.

        Returns:
            The account view, without profile content.
        """
        return AccountInfoResponse.model_validate(
            {
                "id": user.id,
                "email": user.email,
                "username": user.username,
                "is_active": user.is_active,
                "is_verified": user.is_verified,
                "role": user.role,
                "is_superuser": user.is_superuser,
                "is_deleted": user.is_deleted,
                "onboarding_completed": user.onboarding_completed,
                "timezone": user.timezone,
                "language": user.language,
                "theme": user.theme,
                "accent_color": user.accent_color,
                "has_profile_picture": user.profile_picture is not None,
                "last_login": user.last_login,
                "created_at": user.created_at,
                "updated_at": user.updated_at,
                "deleted_at": user.deleted_at,
            }
        )

    async def get_public_profile(self, user_id: uuid.UUID) -> PublicUserResponse:
        """Return the public profile of a live account.

        A closed or deactivated account is reported as missing rather than as
        forbidden, so the endpoint does not disclose that the identifier was
        ever in use.

        Args:
            user_id: Account to read.

        Returns:
            The public profile.

        Raises:
            UserNotFoundError: If no live account carries that identifier.
        """
        cached = await self._cached_public_profile(user_id)
        if cached is not None:
            return cached

        user = await self.users.get_active(user_id)
        if user is None:
            raise UserNotFoundError()

        profile = self.to_public_response(user)
        await self._store_public_profile(user_id, profile)
        return profile

    async def get_by_id(self, user_id: uuid.UUID) -> User:
        """Return an account by identifier, including closed ones.

        Args:
            user_id: Account to load.

        Returns:
            The account.

        Raises:
            UserNotFoundError: If no account carries that identifier.
        """
        user = await self.users.get(user_id)
        if user is None:
            raise UserNotFoundError()
        return user

    # ------------------------------------------------------------------
    # Profile updates
    # ------------------------------------------------------------------
    async def update_profile(self, user: User, payload: UpdateUserRequest) -> UserResponse:
        """Apply a partial profile update.

        Only the keys actually present in the request are written, so omitting
        a field leaves it untouched while sending ``null`` clears it.

        Args:
            user: Account being edited.
            payload: Validated update request.

        Returns:
            The updated profile.

        Raises:
            UserAlreadyExistsError: If the new handle or address is taken.
        """
        changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
        email_changed = False

        if changes.get("username") is not None:
            await self._ensure_username_free(changes["username"], exclude_id=user.id)
        if changes.get("email") is not None:
            await self._ensure_email_free(changes["email"], exclude_id=user.id)
            email_changed = changes["email"] != user.email

        updated = await self.users.update_profile(user, changes)
        if email_changed:
            # The new address has not been confirmed, so the account reverts to
            # unverified until it is.
            updated = await self.users.set_verified(updated, verified=False)
            self.log.info("Account {} changed its email address; verification reset", user.id)

        await self.invalidate(user.id)
        self.log.info("Updated the profile of account {} ({} fields)", user.id, len(changes))
        return self.to_response(updated)

    async def upload_profile_picture(
        self, user: User, content: bytes, *, declared_type: str | None = None
    ) -> ProfileImageResponse:
        """Validate an uploaded image, store it and attach it to the account.

        The format is determined from the file's bytes, never from the declared
        content type or the filename. Any previous picture is deleted once the
        new one is safely stored.

        Args:
            user: Account being edited.
            content: The complete uploaded file.
            declared_type: Content type claimed by the client, logged when it
                disagrees with the detected one.

        Returns:
            The stored image's URL, type and size.

        Raises:
            InvalidImageError: If the file is not a JPG, PNG or WEBP.
            FileTooLargeError: If the file exceeds the configured limit.
        """
        image = validate_image(
            content,
            max_size_bytes=self.settings.MAX_UPLOAD_SIZE_BYTES,
            max_size_mb=self.settings.max_upload_size_mb,
        )
        if declared_type and declared_type != image.content_type:
            self.log.info(
                "Upload declared '{}' but is '{}'; trusting the bytes",
                declared_type,
                image.content_type,
            )

        stored = await self.storage.save(
            content,
            folder=AVATAR_FOLDER,
            extension=image.extension,
            content_type=image.content_type,
        )
        previous_key = user.profile_picture
        await self.users.set_profile_picture(user, stored.key)
        await self.invalidate(user.id)

        if previous_key and previous_key != stored.key:
            await self.storage.delete(previous_key)

        self.log.info("Stored a new profile picture for account {}", user.id)
        return ProfileImageResponse(
            profile_picture_url=stored.url,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
            uploaded_at=utc_now(),
        )

    async def remove_profile_picture(self, user: User) -> UserResponse:
        """Detach and delete the account's profile picture.

        Args:
            user: Account being edited.

        Returns:
            The updated profile.
        """
        key = user.profile_picture
        updated = await self.users.set_profile_picture(user, None)
        await self.invalidate(user.id)
        if key:
            await self.storage.delete(key)
            self.log.info("Removed the profile picture of account {}", user.id)
        return self.to_response(updated)

    # ------------------------------------------------------------------
    # Account lifecycle
    # ------------------------------------------------------------------
    async def delete_account(self, user: User, payload: DeleteAccountRequest) -> User:
        """Close an account after re-authenticating its owner.

        The row is soft-deleted: ``is_active`` becomes false and ``deleted_at``
        is stamped, so nothing the account owns is lost and the closure stays
        auditable.

        Args:
            user: Account to close.
            payload: Confirmation carrying the current password.

        Returns:
            The closed account.

        Raises:
            InvalidCredentialsError: If the password does not match.
        """
        if not verify_password(payload.password.get_secret_value(), user.hashed_password):
            self.log.info("Rejected account closure for {}: wrong password", user.id)
            raise InvalidCredentialsError("The password is incorrect.")

        closed = await self.users.soft_delete(user)
        await self.invalidate(user.id)
        self.log.info(
            "Closed account {}{}",
            user.id,
            f" (reason: {payload.reason})" if payload.reason else "",
        )
        return closed

    async def deactivate_account(self, user: User) -> User:
        """Suspend an account without closing it.

        Unlike a deletion this leaves ``deleted_at`` unset, marking the account
        as dormant rather than closed; an administrator can reactivate it.

        Args:
            user: Account to deactivate.

        Returns:
            The deactivated account.
        """
        deactivated = await self.users.set_active(user, active=False)
        await self.invalidate(user.id)
        self.log.info("Deactivated account {}", user.id)
        return deactivated

    async def reactivate_account(self, user_id: uuid.UUID) -> UserResponse:
        """Reopen a deactivated or closed account.

        Args:
            user_id: Account to reopen.

        Returns:
            The reactivated profile.

        Raises:
            UserNotFoundError: If no account carries that identifier.
        """
        user = await self.get_by_id(user_id)
        restored = await self.users.restore(user)
        await self.invalidate(user_id)
        self.log.info("Reactivated account {}", user_id)
        return self.to_response(restored)

    # ------------------------------------------------------------------
    # Administration
    # ------------------------------------------------------------------
    async def search_users(
        self,
        params: PaginationParams,
        *,
        term: str | None = None,
        is_active: bool | None = None,
        is_verified: bool | None = None,
        role: UserRole | None = None,
        include_deleted: bool = False,
    ) -> Page[User]:
        """Return a page of accounts matching a term and the given filters.

        Args:
            params: Validated pagination and sorting parameters.
            term: Optional free-text term matched against email, handle and
                name columns.
            is_active: Restrict to active or inactive accounts.
            is_verified: Restrict to verified or unverified accounts.
            role: Restrict to accounts holding this authorisation role.
            include_deleted: Whether closed accounts are included.

        Returns:
            A page of accounts.
        """
        filters = self.users.status_filters(
            is_active=is_active,
            is_verified=is_verified,
            role=role,
            include_deleted=include_deleted,
        )
        return await self.users.search_users(params, term=term, filters=filters)

    async def account_statistics(self) -> dict[str, int]:
        """Return how many accounts exist in each state."""
        return await self.users.count_by_status()

    # ------------------------------------------------------------------
    # Uniqueness
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Caching
    #
    # Only the *public* profile is cached. A caller reading their own profile
    # already holds the row — the authentication dependency loaded it — so
    # caching it would save nothing, while a public profile is read by other
    # people and is worth remembering.
    # ------------------------------------------------------------------
    async def invalidate(self, user_id: uuid.UUID) -> None:
        """Drop everything cached about an account.

        Called after every write. The scope's version counter is incremented,
        so any key built from it — now or by a module added later — stops being
        readable in one operation.

        Args:
            user_id: Account whose cached payloads are now stale.
        """
        if self.profiles is None:
            return
        await self.profiles.invalidate_user(user_id)

    async def _cached_public_profile(self, user_id: uuid.UUID) -> PublicUserResponse | None:
        """Return a cached public profile, or ``None`` on a miss."""
        if self.profiles is None:
            return None
        key = await self._public_profile_key(user_id)
        cached = await self.profiles.get(
            key,
            namespace=CacheNamespace.PUBLIC_PROFILE,
            loader=model_loader(PublicUserResponse),
        )
        return cached if isinstance(cached, PublicUserResponse) else None

    async def _store_public_profile(self, user_id: uuid.UUID, profile: PublicUserResponse) -> None:
        """Cache a rendered public profile."""
        if self.profiles is None:
            return
        key = await self._public_profile_key(user_id)
        await self.profiles.set(key, profile, namespace=CacheNamespace.PUBLIC_PROFILE)

    async def _public_profile_key(self, user_id: uuid.UUID) -> str:
        """Return the key a public profile is cached under."""
        assert self.profiles is not None
        return await self.profiles.build_key(
            CacheNamespace.PUBLIC_PROFILE,
            scope=CacheScope.USER,
            scope_id=user_id,
        )

    async def _ensure_username_free(self, username: str, *, exclude_id: uuid.UUID) -> None:
        """Raise when ``username`` belongs to another account."""
        if await self.users.username_exists(username, exclude_id=exclude_id):
            raise UserAlreadyExistsError("This username is already taken.")

    async def _ensure_email_free(self, email: str, *, exclude_id: uuid.UUID) -> None:
        """Raise when ``email`` belongs to another account."""
        if await self.users.email_exists(email, exclude_id=exclude_id):
            raise UserAlreadyExistsError("An account with this email address already exists.")


__all__ = ["UserService"]
