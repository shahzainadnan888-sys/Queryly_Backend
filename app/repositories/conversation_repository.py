"""Data access for :class:`~app.models.conversation.Conversation`."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.models.conversation import Conversation
from app.models.message import Message
from app.repositories.base import BaseRepository, Filters
from app.schemas.pagination import Page, PaginationParams
from app.utils.datetime_utils import utc_now


class ConversationRepository(BaseRepository[Conversation]):
    """Queries scoped to chat conversations.

    Every user-facing method takes the owning ``user_id`` so that a caller can
    never read or mutate another account's thread by guessing an identifier.
    """

    model = Conversation
    searchable_fields: ClassVar[tuple[str, ...]] = ("title",)
    sortable_fields: ClassVar[set[str] | None] = {
        "created_at",
        "updated_at",
        "title",
        "last_message_at",
    }
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "title",
        "created_at",
        "is_pinned",
        "is_archived",
    }

    async def get_for_user(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID
    ) -> Conversation | None:
        """Return a conversation only if it belongs to ``user_id``.

        Args:
            conversation_id: Conversation to fetch.
            user_id: Expected owner.

        Returns:
            The conversation, or ``None`` when it is missing or owned by
            someone else.
        """
        statement = self._select().where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_with_messages(
        self, conversation_id: uuid.UUID, *, user_id: uuid.UUID | None = None
    ) -> Conversation | None:
        """Return a conversation with its messages eagerly loaded.

        Args:
            conversation_id: Conversation to fetch.
            user_id: When given, restrict the lookup to that owner.

        Returns:
            The conversation with ``messages`` populated, or ``None``.
        """
        statement = (
            self._select()
            .options(selectinload(Conversation.messages))
            .where(Conversation.id == conversation_id)
        )
        if user_id is not None:
            statement = statement.where(Conversation.user_id == user_id)
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def list_for_user(
        self, user_id: uuid.UUID, params: PaginationParams, *, filters: Filters = None
    ) -> Page[Conversation]:
        """Return a page of a user's conversations, newest first by default.

        Args:
            user_id: Owner whose threads to list.
            params: Validated pagination parameters.
            filters: Extra equality filters merged with the ownership filter.

        Returns:
            A page of conversations.
        """
        combined: dict[str, object] = {"user_id": user_id}
        if isinstance(filters, dict):
            combined |= filters
        return await self.paginate(params, filters=combined)

    async def search_for_user(
        self, user_id: uuid.UUID, term: str, params: PaginationParams
    ) -> Page[Conversation]:
        """Return a page of the user's conversations matching ``term``.

        Args:
            user_id: Owner whose threads to search.
            term: Free-text term matched against the title.
            params: Validated pagination parameters.

        Returns:
            A page of matching conversations.
        """
        return await self.search(term, params, filters={"user_id": user_id})

    async def list_by_activity(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        archived: bool | None = None,
        pinned: bool | None = None,
    ) -> Page[Conversation]:
        """Return a user's conversations ordered by pin, then recent activity.

        A conversation with no messages yet falls back to its creation time, so
        a freshly started thread still appears at the top of the list.

        Args:
            user_id: Owner whose threads to list.
            params: Validated pagination parameters. An explicit ``sort_by``
                takes precedence over the activity ordering.
            archived: Keep only archived or unarchived threads. ``None`` keeps
                both.
            pinned: Keep only pinned or unpinned threads. ``None`` keeps both.

        Returns:
            A page of conversations, pinned first.
        """
        filters: dict[str, Any] = {"user_id": user_id}
        if archived is not None:
            filters["is_archived"] = archived
        if pinned is not None:
            filters["is_pinned"] = pinned

        if params.sort_by:
            return await self.paginate(params, filters=filters)

        base = self._filtered(filters)
        total = await self._count_for(base)
        recency = func.coalesce(Conversation.last_message_at, Conversation.created_at)
        statement = (
            base.order_by(Conversation.is_pinned.desc(), recency.desc())
            .limit(params.limit)
            .offset(params.offset)
        )
        result = await self.session.execute(statement)
        return Page.create(
            result.scalars().all(),
            page=params.page,
            page_size=params.page_size,
            total_items=total,
        )

    async def set_pinned(self, conversation: Conversation, *, pinned: bool) -> Conversation:
        """Pin or unpin a conversation.

        Args:
            conversation: Thread to update.
            pinned: Whether it should be pinned.

        Returns:
            The updated conversation.
        """
        return await self.update(conversation, is_pinned=pinned)

    async def set_archived(self, conversation: Conversation, *, archived: bool) -> Conversation:
        """Archive or restore a conversation.

        Archiving stamps ``archived_at`` and unpins the thread: a hidden
        conversation pinned to the top of a list nobody sees is a contradiction.

        Args:
            conversation: Thread to update.
            archived: Whether it should be archived.

        Returns:
            The updated conversation.
        """
        if archived:
            return await self.update(
                conversation, is_archived=True, archived_at=utc_now(), is_pinned=False
            )
        return await self.update(conversation, is_archived=False, archived_at=None)

    async def count_by_state(self, user_id: uuid.UUID) -> dict[str, int]:
        """Return how many of a user's conversations are in each state.

        One grouped query rather than three counts, because a dashboard asks
        for all of them at once.

        Args:
            user_id: Owner whose threads to summarise.

        Returns:
            Counts keyed ``total``, ``archived`` and ``pinned``.
        """
        statement = select(
            func.count(),
            func.count().filter(Conversation.is_archived.is_(True)),
            func.count().filter(Conversation.is_pinned.is_(True)),
        ).where(Conversation.user_id == user_id)
        total, archived, pinned = (await self.session.execute(statement)).one()
        return {"total": int(total), "archived": int(archived), "pinned": int(pinned)}

    async def record_exchange(
        self,
        conversation: Conversation,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        model: str | None = None,
        when: datetime | None = None,
    ) -> Conversation:
        """Add an exchange's usage to a conversation and stamp its activity.

        Args:
            conversation: Thread the exchange belongs to.
            prompt_tokens: Tokens consumed by the prompt.
            completion_tokens: Tokens produced by the model.
            model: Model that produced the reply.
            when: Activity timestamp. Defaults to now (UTC).

        Returns:
            The updated conversation.
        """
        conversation.record_usage(
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, model=model
        )
        conversation.last_message_at = when or utc_now()
        await self.session.flush()
        await self.session.refresh(conversation)
        return conversation

    async def touch(
        self, conversation: Conversation, *, when: datetime | None = None
    ) -> Conversation:
        """Mark a conversation as active without recording any usage.

        Args:
            conversation: Thread to stamp.
            when: Activity timestamp. Defaults to now (UTC).

        Returns:
            The updated conversation.
        """
        conversation.last_message_at = when or utc_now()
        await self.session.flush()
        return conversation

    async def total_tokens_for_user(self, user_id: uuid.UUID) -> int:
        """Return the tokens consumed across all of a user's conversations."""
        statement = select(func.coalesce(func.sum(Conversation.total_tokens), 0)).where(
            Conversation.user_id == user_id
        )
        result = await self.session.execute(statement)
        return int(result.scalar_one())

    async def rename(self, conversation: Conversation, title: str) -> Conversation:
        """Set a new title on a conversation.

        Args:
            conversation: Thread to rename.
            title: New title.

        Returns:
            The updated conversation.
        """
        return await self.update(conversation, title=title.strip())

    async def count_for_user(self, user_id: uuid.UUID) -> int:
        """Return how many conversations a user owns."""
        return await self.count(filters={"user_id": user_id})

    async def message_counts(self, conversation_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Return the number of messages held by each given conversation.

        Args:
            conversation_ids: Conversations to count messages for.

        Returns:
            A mapping of conversation id to message count; conversations
            without messages are reported as ``0``.
        """
        if not conversation_ids:
            return {}
        statement = (
            select(Message.conversation_id, func.count(Message.id))
            .where(Message.conversation_id.in_(conversation_ids))
            .group_by(Message.conversation_id)
        )
        result = await self.session.execute(statement)
        counts = dict.fromkeys(conversation_ids, 0)
        counts.update({row[0]: int(row[1]) for row in result.all()})
        return counts

    async def delete_for_user(self, conversation_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        """Delete a conversation owned by ``user_id``.

        Messages are removed by the ``ON DELETE CASCADE`` foreign key.

        Args:
            conversation_id: Conversation to delete.
            user_id: Expected owner.

        Returns:
            ``True`` when a conversation was deleted.
        """
        conversation = await self.get_for_user(conversation_id, user_id)
        if conversation is None:
            return False
        await self.delete(conversation)
        return True

    async def delete_all_for_user(self, user_id: uuid.UUID) -> int:
        """Delete every conversation owned by a user and return the row count."""
        return await self.delete_where(user_id=user_id)


__all__ = ["ConversationRepository"]
