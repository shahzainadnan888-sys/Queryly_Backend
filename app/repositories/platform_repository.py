"""Data access for the activity timeline, generated images, settings and usage.

Four small aggregates share one module because each carries only a handful of
queries; splitting them into four files would spread very little behaviour very
thinly.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import ClassVar

from sqlalchemy import func, select

from app.common.enums import ActivityType, ImageStatus
from app.models.activity import Activity
from app.models.ai_usage import AIUsage
from app.models.generated_image import GeneratedImage
from app.models.user_settings import UserSettings
from app.repositories.base import BaseRepository
from app.schemas.pagination import Page, PaginationParams
from app.utils.pagination import apply_pagination


class ActivityRepository(BaseRepository[Activity]):
    """Queries over the audit timeline."""

    model = Activity
    searchable_fields: ClassVar[tuple[str, ...]] = ("title", "description")
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "activity_type"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "activity_type",
        "created_at",
    }

    async def paginate_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        activity_type: ActivityType | None = None,
    ) -> Page[Activity]:
        """Return a page of an account's timeline, newest first.

        Args:
            user_id: Account whose timeline is listed.
            params: Validated pagination parameters.
            activity_type: Restrict to one kind of action.

        Returns:
            A page of activity entries.
        """
        filters: dict[str, object] = {"user_id": user_id}
        if activity_type is not None:
            filters["activity_type"] = activity_type
        return await self.paginate(params, filters=filters)

    async def recent_for_user(self, user_id: uuid.UUID, *, limit: int) -> Sequence[Activity]:
        """Return an account's most recent actions.

        Args:
            user_id: Account to inspect.
            limit: Largest number of entries to return.

        Returns:
            The newest entries first.
        """
        result = await self.session.execute(
            select(Activity)
            .where(Activity.user_id == user_id)
            .order_by(Activity.created_at.desc())
            .limit(limit)
        )
        return result.scalars().all()

    async def clear_for_user(self, user_id: uuid.UUID) -> int:
        """Erase an account's timeline.

        Args:
            user_id: Account whose timeline is erased.

        Returns:
            The number of entries removed.
        """
        return await self.delete_where(user_id=user_id)


class GeneratedImageRepository(BaseRepository[GeneratedImage]):
    """Queries over image-generation jobs."""

    model = GeneratedImage
    searchable_fields: ClassVar[tuple[str, ...]] = ("prompt", "negative_prompt")
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "status"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "provider",
        "status",
        "created_at",
    }

    async def get_for_user(self, image_id: uuid.UUID, user_id: uuid.UUID) -> GeneratedImage | None:
        """Return a job only when it belongs to the given account.

        Args:
            image_id: Job to load.
            user_id: Account that must own it.

        Returns:
            The job, or ``None``.
        """
        result = await self.session.execute(
            select(GeneratedImage).where(
                GeneratedImage.id == image_id, GeneratedImage.user_id == user_id
            )
        )
        return result.scalar_one_or_none()

    async def paginate_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: ImageStatus | None = None,
    ) -> Page[GeneratedImage]:
        """Return a page of an account's generation history, newest first.

        Args:
            user_id: Account whose history is listed.
            params: Validated pagination parameters.
            status: Restrict to one lifecycle state.

        Returns:
            A page of jobs.
        """
        filters: dict[str, object] = {"user_id": user_id}
        if status is not None:
            filters["status"] = status
        return await self.paginate(params, filters=filters)

    async def count_for_user(self, user_id: uuid.UUID, *, status: ImageStatus | None = None) -> int:
        """Return how many jobs an account has run.

        Args:
            user_id: Account to count for.
            status: Restrict to one lifecycle state.

        Returns:
            The number of jobs.
        """
        filters: dict[str, object] = {"user_id": user_id}
        if status is not None:
            filters["status"] = status
        return await self.count(filters=filters)


class UserSettingsRepository(BaseRepository[UserSettings]):
    """Queries over per-account preferences."""

    model = UserSettings
    filterable_fields: ClassVar[set[str] | None] = {"id", "user_id"}

    async def get_for_user(self, user_id: uuid.UUID) -> UserSettings | None:
        """Return an account's preferences, or ``None`` when never saved.

        Args:
            user_id: Account to load preferences for.

        Returns:
            The settings row, or ``None``.
        """
        result = await self.session.execute(
            select(UserSettings).where(UserSettings.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def get_or_create(self, user_id: uuid.UUID) -> UserSettings:
        """Return an account's preferences, creating defaults if absent.

        Every column carries a default, so the created row is complete and
        callers never have to reason about a half-populated settings object.

        Args:
            user_id: Account to load or initialise preferences for.

        Returns:
            The settings row.
        """
        existing = await self.get_for_user(user_id)
        if existing is not None:
            return existing
        return await self.create(user_id=user_id)


class AIUsageRepository(BaseRepository[AIUsage]):
    """Queries over the model-usage ledger."""

    model = AIUsage
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "total_tokens", "estimated_cost"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "conversation_id",
        "model",
        "created_at",
    }

    async def paginate_for_user(
        self, user_id: uuid.UUID, params: PaginationParams
    ) -> Page[AIUsage]:
        """Return a page of an account's usage ledger, newest first.

        Args:
            user_id: Account whose ledger is listed.
            params: Validated pagination parameters.

        Returns:
            A page of ledger entries.
        """
        return await self.paginate(params, filters={"user_id": user_id})

    async def totals_for_user(
        self,
        user_id: uuid.UUID,
        *,
        since: datetime | None = None,
    ) -> dict[str, int | float]:
        """Return an account's aggregate consumption.

        Summed in the database rather than by loading the ledger: a busy
        account accumulates a row per completion, and totalling those in Python
        would grow linearly with usage for a number the database returns in one
        pass.

        Args:
            user_id: Account to total.
            since: Only count entries recorded at or after this instant.

        Returns:
            Prompt, completion and total tokens, the request count and the
            estimated cost.
        """
        statement = select(
            func.coalesce(func.sum(AIUsage.prompt_tokens), 0),
            func.coalesce(func.sum(AIUsage.completion_tokens), 0),
            func.coalesce(func.sum(AIUsage.total_tokens), 0),
            func.coalesce(func.sum(AIUsage.estimated_cost), 0),
            func.count(AIUsage.id),
        ).where(AIUsage.user_id == user_id)
        if since is not None:
            statement = statement.where(AIUsage.created_at >= since)

        prompt, completion, total, cost, requests = (await self.session.execute(statement)).one()
        return {
            "prompt_tokens": int(prompt),
            "completion_tokens": int(completion),
            "total_tokens": int(total),
            "estimated_cost": float(Decimal(cost)),
            "requests": int(requests),
        }

    async def usage_by_model(self, user_id: uuid.UUID) -> dict[str, int]:
        """Return how many tokens each model consumed for an account.

        Args:
            user_id: Account to break down.

        Returns:
            A mapping of model name to total tokens, heaviest first.
        """
        result = await self.session.execute(
            select(AIUsage.model, func.coalesce(func.sum(AIUsage.total_tokens), 0))
            .where(AIUsage.user_id == user_id)
            .group_by(AIUsage.model)
            .order_by(func.coalesce(func.sum(AIUsage.total_tokens), 0).desc())
        )
        return {model: int(tokens) for model, tokens in result.all()}

    async def recent_for_user(self, user_id: uuid.UUID, *, limit: int = 20) -> Sequence[AIUsage]:
        """Return an account's most recent ledger entries.

        Args:
            user_id: Account to inspect.
            limit: Largest number of entries to return.

        Returns:
            The newest entries first.
        """
        params = PaginationParams(page=1, page_size=limit)
        statement = apply_pagination(
            select(AIUsage).where(AIUsage.user_id == user_id).order_by(AIUsage.created_at.desc()),
            params,
        )
        result = await self.session.execute(statement)
        return result.scalars().all()


__all__ = [
    "AIUsageRepository",
    "ActivityRepository",
    "GeneratedImageRepository",
    "UserSettingsRepository",
]
