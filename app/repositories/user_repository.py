"""Data access for :class:`~app.models.user.User`."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import func, select

from app.common.enums import UserRole
from app.models.user import User
from app.repositories.base import BaseRepository, Filters
from app.schemas.pagination import Page, PaginationParams
from app.utils.datetime_utils import utc_now


class UserRepository(BaseRepository[User]):
    """Queries scoped to user accounts.

    Email addresses and usernames are matched case-insensitively because both
    are stored normalised: the caller may pass either casing.
    """

    model = User
    searchable_fields: ClassVar[tuple[str, ...]] = (
        "email",
        "username",
        "full_name",
        "first_name",
        "last_name",
    )
    sortable_fields: ClassVar[set[str] | None] = {
        "created_at",
        "updated_at",
        "email",
        "username",
        "role",
        "last_login",
        "deleted_at",
    }
    # ``is_superuser`` is deliberately absent: it is a hybrid derived from
    # ``role``, and the filter machinery only resolves mapped columns, so
    # accepting it here would silently drop the condition and widen the result
    # set. Callers filter on ``role`` instead and get an error if they do not.
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "email",
        "username",
        "role",
        "onboarding_completed",
        "is_active",
        "is_verified",
        "country",
        "city",
        "language",
        "last_location_at",
        "created_at",
        "last_login",
        "deleted_at",
    }

    #: Columns a user may edit on their own profile. Anything outside this set
    #: — the flags, the digest, the audit columns — is unreachable from a
    #: profile update, whatever the request body contains.
    EDITABLE_PROFILE_FIELDS: ClassVar[frozenset[str]] = frozenset(
        {
            "username",
            "email",
            "first_name",
            "last_name",
            "full_name",
            "bio",
            "country",
            "city",
            "timezone",
            "language",
            "profile_picture",
        }
    )

    async def get_by_email(self, email: str) -> User | None:
        """Return the account owning ``email``, or ``None``.

        Args:
            email: Address to look up, in any casing.

        Returns:
            The matching user, if one exists.
        """
        statement = self._select().where(func.lower(User.email) == email.strip().lower())
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_username(self, username: str) -> User | None:
        """Return the account owning ``username``, or ``None``.

        Args:
            username: Handle to look up, in any casing.

        Returns:
            The matching user, if one exists.
        """
        statement = self._select().where(func.lower(User.username) == username.strip().lower())
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_identifier(self, identifier: str) -> User | None:
        """Return the account matching an email address *or* a username.

        Args:
            identifier: Email address or username.

        Returns:
            The matching user, if one exists.
        """
        if "@" in identifier:
            return await self.get_by_email(identifier)
        return await self.get_by_username(identifier)

    async def email_exists(self, email: str, *, exclude_id: uuid.UUID | None = None) -> bool:
        """Return whether ``email`` is already taken.

        Args:
            email: Address to test.
            exclude_id: Account allowed to own the address, used when updating
                an existing user.

        Returns:
            ``True`` when another account already uses the address.
        """
        return await self._value_taken(func.lower(User.email), email.lower(), exclude_id)

    async def username_exists(self, username: str, *, exclude_id: uuid.UUID | None = None) -> bool:
        """Return whether ``username`` is already taken.

        Args:
            username: Handle to test.
            exclude_id: Account allowed to own the handle, used when updating
                an existing user.

        Returns:
            ``True`` when another account already uses the handle.
        """
        return await self._value_taken(func.lower(User.username), username.lower(), exclude_id)

    async def list_active(self, params: PaginationParams, *, filters: Filters = None) -> Page[User]:
        """Return a page of active accounts.

        Args:
            params: Validated pagination parameters.
            filters: Extra filters combined with the active-account filter.

        Returns:
            A page of active users.
        """
        combined: dict[str, Any] = {"is_active": True}
        if isinstance(filters, dict):
            combined |= filters
        return await self.paginate(params, filters=combined)

    async def mark_logged_in(self, user: User, *, when: datetime | None = None) -> User:
        """Stamp the account's last successful sign-in time.

        Args:
            user: Account to stamp.
            when: Timestamp to record. Defaults to now (UTC).

        Returns:
            The updated user.
        """
        return await self.update(user, last_login=when or utc_now())

    async def update_profile(self, user: User, changes: dict[str, Any]) -> User:
        """Apply profile changes, ignoring anything outside the editable set.

        Filtering here — rather than trusting the caller — means a request body
        can never reach ``role`` or ``hashed_password`` however the payload is
        shaped.

        Args:
            user: Account to update.
            changes: Field/value pairs from the request.

        Returns:
            The updated user.
        """
        allowed = {
            field: value
            for field, value in changes.items()
            if field in self.EDITABLE_PROFILE_FIELDS
        }
        if not allowed:
            return user
        return await self.update(user, **allowed)

    async def set_profile_picture(self, user: User, key: str | None) -> User:
        """Store, or clear, the storage key of a profile picture.

        Args:
            user: Account to update.
            key: Storage key returned by the file backend, or ``None`` to clear.

        Returns:
            The updated user.
        """
        return await self.update(user, profile_picture=key)

    async def soft_delete(self, user: User) -> User:
        """Close an account without removing the row.

        Deactivates the account and stamps ``deleted_at``, so the conversations,
        history and favourites that reference it stay intact.

        Args:
            user: Account to close.

        Returns:
            The closed account.
        """
        user.mark_deleted()
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def restore(self, user: User) -> User:
        """Reopen a soft-deleted account.

        Args:
            user: Account to reopen.

        Returns:
            The reactivated account.
        """
        user.restore()
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def get_active(self, user_id: uuid.UUID) -> User | None:
        """Return an account only while it is active and not soft-deleted.

        Args:
            user_id: Account to load.

        Returns:
            The account, or ``None`` when it is missing, closed or deactivated.
        """
        statement = self._select().where(
            User.id == user_id, User.is_active.is_(True), User.deleted_at.is_(None)
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_active_by_username(self, username: str) -> User | None:
        """Return the live account owning ``username``, or ``None``.

        Args:
            username: Handle to look up, in any casing.

        Returns:
            The account, or ``None`` when it is missing, closed or deactivated.
        """
        statement = self._select().where(
            func.lower(User.username) == username.strip().lower(),
            User.is_active.is_(True),
            User.deleted_at.is_(None),
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def find_active_users(
        self, params: PaginationParams, *, filters: Filters = None
    ) -> Page[User]:
        """Return a page of accounts that are active and not soft-deleted.

        Args:
            params: Validated pagination parameters.
            filters: Extra equality filters merged with the liveness filter.

        Returns:
            A page of live accounts.
        """
        combined: dict[str, Any] = {"is_active": True, "deleted_at": None}
        if isinstance(filters, dict):
            combined |= filters
        return await self.paginate(params, filters=combined)

    @staticmethod
    def status_filters(
        *,
        is_active: bool | None = None,
        is_verified: bool | None = None,
        role: UserRole | None = None,
        include_deleted: bool = False,
    ) -> dict[str, Any]:
        """Return the equality filters describing an account-status query.

        Built here rather than in each caller so the administration endpoints
        and the account search cannot drift into two different meanings of
        "active" — in particular, whether a closed account counts as one.

        Args:
            is_active: Keep only active or inactive accounts.
            is_verified: Keep only verified or unverified accounts.
            role: Keep only accounts holding this authorisation role.
            include_deleted: Whether closed accounts are included. They are
                excluded by default: a closed account is not what a caller
                listing accounts is usually looking for.

        Returns:
            Filters suitable for :meth:`search_users`.
        """
        filters: dict[str, Any] = {}
        if is_active is not None:
            filters["is_active"] = is_active
        if is_verified is not None:
            filters["is_verified"] = is_verified
        if role is not None:
            filters["role"] = role
        if not include_deleted:
            filters["deleted_at"] = None
        return filters

    async def count_by_role(self, role: UserRole, *, active_only: bool = True) -> int:
        """Return how many accounts hold ``role``.

        Args:
            role: Role to count.
            active_only: Whether to exclude deactivated accounts.

        Returns:
            The number of matching accounts.
        """
        filters: dict[str, Any] = {"role": role}
        if active_only:
            filters["is_active"] = True
        return await self.count(filters=filters)

    async def set_role(self, user: User, role: UserRole) -> User:
        """Assign an authorisation role to an account.

        Args:
            user: Account to modify.
            role: Role to grant.

        Returns:
            The updated user.
        """
        return await self.update(user, role=role)

    async def complete_onboarding(self, user: User) -> User:
        """Mark the first-run onboarding flow as finished.

        Args:
            user: Account to update.

        Returns:
            The updated user.
        """
        return await self.update(user, onboarding_completed=True)

    async def search_users(
        self,
        params: PaginationParams,
        *,
        term: str | None = None,
        filters: Filters = None,
    ) -> Page[User]:
        """Return a page of accounts matching a term and a set of filters.

        The term is matched case-insensitively against the email address, the
        handle and the name columns.

        Args:
            params: Validated pagination parameters.
            term: Optional free-text term.
            filters: Optional equality filters, e.g. ``{"is_active": True}``.

        Returns:
            A page of matching accounts.
        """
        if term and term.strip():
            return await self.search(term, params, filters=filters)
        return await self.paginate(params, filters=filters)

    async def count_by_status(self) -> dict[str, int]:
        """Return how many accounts are active, verified and soft-deleted.

        One query with filtered aggregates rather than four round trips: these
        are read together on every administration dashboard load.

        Returns:
            A mapping with the ``active``, ``inactive``, ``verified``,
            ``deleted`` and ``total`` counters.
        """
        statement = select(
            func.count(User.id),
            func.count(User.id).filter(User.is_active.is_(True)),
            func.count(User.id).filter(User.is_verified.is_(True)),
            func.count(User.id).filter(User.deleted_at.is_not(None)),
        )
        total, active, verified, deleted = (await self.session.execute(statement)).one()
        return {
            "total": int(total),
            "active": int(active),
            "inactive": int(total) - int(active),
            "verified": int(verified),
            "deleted": int(deleted),
        }

    async def update_password(self, user: User, hashed_password: str) -> User:
        """Store a new password digest on an account.

        The repository never sees a clear-text password: hashing happens in
        :mod:`app.core.password` before the value reaches this layer.

        Args:
            user: Account to update.
            hashed_password: The new digest.

        Returns:
            The updated user.
        """
        return await self.update(user, hashed_password=hashed_password)

    async def update_location(self, user: User, *, latitude: float, longitude: float) -> User:
        """Record the coordinates a user was last known to be at.

        Args:
            user: Account to update.
            latitude: Latitude in decimal degrees.
            longitude: Longitude in decimal degrees.

        Returns:
            The updated user.
        """
        return await self.update(
            user,
            last_latitude=latitude,
            last_longitude=longitude,
            last_location_at=utc_now(),
        )

    async def clear_location(self, user: User) -> User:
        """Forget the coordinates held for a user.

        Args:
            user: Account to update.

        Returns:
            The updated user.
        """
        return await self.update(
            user, last_latitude=None, last_longitude=None, last_location_at=None
        )

    async def set_active(self, user: User, *, active: bool) -> User:
        """Enable or disable an account.

        Args:
            user: Account to modify.
            active: Desired state.

        Returns:
            The updated user.
        """
        return await self.update(user, is_active=active)

    async def set_verified(self, user: User, *, verified: bool = True) -> User:
        """Mark the account's email address as verified or unverified.

        Args:
            user: Account to modify.
            verified: Desired state.

        Returns:
            The updated user.
        """
        return await self.update(user, is_verified=verified)

    async def count_active(self) -> int:
        """Return the number of active accounts."""
        return await self.count(filters={"is_active": True})

    async def get_by_emails(self, emails: Sequence[str]) -> Sequence[User]:
        """Return every account whose email is in ``emails``.

        Args:
            emails: Addresses to look up, in any casing.

        Returns:
            The matching users.
        """
        if not emails:
            return []
        normalised = [email.strip().lower() for email in emails]
        result = await self.session.execute(
            self._select().where(func.lower(User.email).in_(normalised))
        )
        return result.scalars().all()

    async def _value_taken(self, column: Any, value: str, exclude_id: uuid.UUID | None) -> bool:
        """Return whether ``column`` already holds ``value`` on another row."""
        statement = select(User.id).where(column == value.strip())
        if exclude_id is not None:
            statement = statement.where(User.id != exclude_id)
        result = await self.session.execute(statement.limit(1))
        return result.first() is not None


__all__ = ["UserRepository"]
