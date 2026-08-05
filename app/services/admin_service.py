"""Platform administration.

Everything here acts on someone else's account, so two rules hold throughout.

**Deletion is soft.** Disabling or deleting an account sets flags and stamps a
time; it never removes the row, because the conversations, searches and
bookmarks hanging off it are the user's data and a mistaken click must be
undoable.

**An administrator cannot lock themselves out.** The service refuses to disable
or delete the account making the request, and refuses to remove the last
superuser — the two ways an operator turns a bad afternoon into a support
ticket nobody can action.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.common.enums import UserRole
from app.core.config import Settings
from app.core.constants import ComponentName
from app.core.database import db_manager
from app.core.exceptions import ForbiddenError, UserNotFoundError
from app.core.redis import redis_manager
from app.models.user import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.favorite_repository import FavoriteRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.search_history_repository import SearchHistoryRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin import (
    AdminUserDetail,
    DatabaseStatistics,
    PlatformStatistics,
    UserStatistics,
)
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService
from app.services.cache_service import CacheService
from app.services.metrics_service import MetricsService, metrics


class AdminService(BaseService):
    """Reads and moderates accounts, and reports on the platform."""

    def __init__(
        self,
        *,
        users: UserRepository,
        conversations: ConversationRepository,
        messages: MessageRepository,
        history: SearchHistoryRepository,
        favorites: FavoriteRepository,
        cache: CacheService | None = None,
        recorder: MetricsService | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to the repositories it reads and writes.

        Args:
            users: Repository owning account persistence.
            conversations: Repository owning conversation persistence.
            messages: Repository owning message persistence.
            history: Repository owning search history.
            favorites: Repository owning bookmarks.
            cache: Application cache, invalidated when an account changes.
            recorder: Metrics registry backing the platform report.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=users.session, config=config)
        self.users = users
        self.conversations = conversations
        self.messages = messages
        self.history = history
        self.favorites = favorites
        self.cache_service = cache
        self.metrics = recorder or metrics

    # ------------------------------------------------------------------
    # Accounts
    # ------------------------------------------------------------------
    async def list_users(
        self,
        params: PaginationParams,
        *,
        term: str | None = None,
        is_active: bool | None = None,
        is_verified: bool | None = None,
        role: UserRole | None = None,
        include_deleted: bool = False,
    ) -> Page[User]:
        """Return a page of accounts, filtered as asked.

        Args:
            params: Validated pagination parameters.
            term: Free-text term matched against email, username and name.
            is_active: Keep only active or inactive accounts.
            is_verified: Keep only verified or unverified accounts.
            role: Keep only accounts holding this authorisation role.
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

    async def get_user(self, user_id: uuid.UUID) -> User:
        """Return one account, including a closed one.

        Args:
            user_id: Account to read.

        Returns:
            The account.

        Raises:
            UserNotFoundError: If no account carries that identifier.
        """
        user = await self.users.get(user_id)
        if user is None:
            raise UserNotFoundError()
        return user

    async def user_detail(self, user_id: uuid.UUID) -> AdminUserDetail:
        """Return an account together with what it owns.

        Args:
            user_id: Account to describe.

        Returns:
            The account's identity, flags and per-aggregate counts.
        """
        user = await self.get_user(user_id)
        return AdminUserDetail(
            id=user.id,
            email=user.email,
            username=user.username,
            display_name=user.display_name,
            is_active=user.is_active,
            is_verified=user.is_verified,
            role=user.role,
            is_superuser=user.is_superuser,
            is_deleted=user.is_deleted,
            last_login=user.last_login,
            created_at=user.created_at,
            deleted_at=user.deleted_at,
            conversations=await self.conversations.count_for_user(user.id),
            messages=await self.messages.count_for_user(user.id),
            searches=await self.history.count(filters={"user_id": user.id}),
            favorites=await self.favorites.count(filters={"user_id": user.id}),
            total_tokens=await self.conversations.total_tokens_for_user(user.id),
        )

    async def set_enabled(
        self, user_id: uuid.UUID, *, enabled: bool, acting_admin: User
    ) -> AdminUserDetail:
        """Enable or disable an account.

        Args:
            user_id: Account to update.
            enabled: Whether it should be usable.
            acting_admin: The administrator making the change.

        Returns:
            The updated account.

        Raises:
            ForbiddenError: If an administrator tries to disable themselves.
            UserNotFoundError: If no account carries that identifier.
        """
        user = await self.get_user(user_id)
        if not enabled:
            self._refuse_self_harm(user, acting_admin, action="disable")

        await self.users.set_active(user, active=enabled)
        if enabled and user.is_deleted:
            await self.users.restore(user)

        await self._invalidate(user.id)
        self.log.info(
            "Administrator {} {} account {}",
            acting_admin.id,
            "enabled" if enabled else "disabled",
            user_id,
        )
        return await self.user_detail(user_id)

    async def delete_user(self, user_id: uuid.UUID, *, acting_admin: User) -> AdminUserDetail:
        """Close an account without removing anything it owns.

        Args:
            user_id: Account to close.
            acting_admin: The administrator making the change.

        Returns:
            The closed account.

        Raises:
            ForbiddenError: If an administrator tries to close their own
                account, or the last remaining superuser account.
            UserNotFoundError: If no account carries that identifier.
        """
        user = await self.get_user(user_id)
        self._refuse_self_harm(user, acting_admin, action="delete")

        if user.is_superuser and await self._superuser_count() <= 1:
            raise ForbiddenError("The last administrator account cannot be closed.")

        await self.users.soft_delete(user)
        await self._invalidate(user.id)
        self.log.warning("Administrator {} closed account {}", acting_admin.id, user_id)
        return await self.user_detail(user_id)

    async def user_statistics(self) -> UserStatistics:
        """Return how many accounts exist, by status."""
        counts = await self.users.count_by_status()
        return UserStatistics(
            total=counts.get("total", 0),
            active=counts.get("active", 0),
            inactive=counts.get("inactive", 0),
            verified=counts.get("verified", 0),
            deleted=counts.get("deleted", 0),
            superusers=await self._superuser_count(),
        )

    # ------------------------------------------------------------------
    # Platform
    # ------------------------------------------------------------------
    async def platform_statistics(self) -> PlatformStatistics:
        """Return the size of the platform and the load on this worker.

        Returns:
            Account, conversation, message, search and bookmark totals
            alongside the request and cache counters this process has seen.
        """
        return PlatformStatistics(
            users=await self.user_statistics(),
            conversations=await self.conversations.count(),
            messages=await self.messages.count(),
            searches=await self.history.count(),
            favorites=await self.favorites.count(),
            requests=self.metrics.request_snapshot()["total"],
            cache=self.metrics.cache_snapshot(),
            uptime_seconds=self.metrics.snapshot()["uptime_seconds"],
        )

    async def database_statistics(self) -> DatabaseStatistics:
        """Return per-table row counts and the connection-pool state.

        The counts are exact rather than estimated: these tables are small
        enough for that to be cheap, and an operator comparing two environments
        wants the real number.
        """
        tables = {
            "users": await self.users.count(),
            "conversations": await self.conversations.count(),
            "messages": await self.messages.count(),
            "search_history": await self.history.count(),
            "favorites": await self.favorites.count(),
        }
        health = await db_manager.health() if db_manager.is_connected else {"healthy": False}
        return DatabaseStatistics(
            healthy=bool(health.get("healthy")),
            latency_ms=health.get("latency_ms"),
            host=str(health.get("host", "")),
            pool=pool if isinstance(pool := health.get("pool"), dict) else {},
            tables=tables,
            rows=sum(tables.values()),
        )

    async def cache_statistics(self) -> dict[str, Any]:
        """Return what is cached and how well the cache is working."""
        report: dict[str, Any] = {
            "effectiveness": self.metrics.cache_snapshot(),
            "component": ComponentName.REDIS.value,
        }
        if self.cache_service is not None:
            report.update(await self.cache_service.stats())
        return report

    @staticmethod
    async def redis_statistics() -> dict[str, Any]:
        """Return Redis health, latency and connection-pool usage."""
        if not redis_manager.is_connected:
            return {"healthy": False, "reason": "Client is not initialised."}
        return await redis_manager.health(reconnect_on_failure=False)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @staticmethod
    def _refuse_self_harm(target: User, acting_admin: User, *, action: str) -> None:
        """Stop an administrator from locking themselves out.

        Raises:
            ForbiddenError: If the target is the acting administrator.
        """
        if target.id == acting_admin.id:
            raise ForbiddenError(f"You cannot {action} your own account.")

    async def _superuser_count(self) -> int:
        """Return how many live administrator accounts exist."""
        return await self.users.count_by_role(UserRole.ADMIN)

    async def _invalidate(self, user_id: uuid.UUID) -> None:
        """Drop everything cached for an account after moderating it."""
        if self.cache_service is None:
            return
        await self.cache_service.invalidate_user(user_id)


__all__ = ["AdminService"]
