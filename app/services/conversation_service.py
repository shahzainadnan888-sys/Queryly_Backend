"""Conversation lifecycle and ownership.

Every method that names a conversation also takes the owner, and looks the two
up together: a caller can never reach another account's thread by guessing an
identifier, and a thread that exists but belongs to someone else is reported as
missing rather than forbidden.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from app.core.config import Settings
from app.core.constants import CONVERSATION_TITLE_MAX_LENGTH, DEFAULT_CONVERSATION_TITLE
from app.core.exceptions import ConversationNotFoundError
from app.core.sanitization import sanitize_text
from app.models.conversation import Conversation
from app.repositories.conversation_repository import ConversationRepository
from app.schemas.chat import ConversationResponse, TokenUsageResponse
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService
from app.services.cache_service import CacheService
from app.utils.strings import truncate


class ConversationService(BaseService):
    """Creates, lists, renames and deletes conversations."""

    def __init__(
        self,
        *,
        conversations: ConversationRepository,
        cache: CacheService | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to the conversation repository.

        Args:
            conversations: Repository owning conversation persistence.
            cache: Application cache holding rendered conversation lists.
                Optional; without it the lists are read from the database.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=conversations.session, config=config)
        self.conversations = conversations
        self.cache_service = cache

    async def invalidate(self, user_id: uuid.UUID) -> None:
        """Drop every cached payload belonging to a user.

        Called after any write that changes what a listing would return — a new
        thread, a rename, a new exchange, a deletion. The conversation cache
        shares the user's scope, so one increment covers the list, the detail
        views and the message pages together.

        Args:
            user_id: Owner whose cached payloads are now stale.
        """
        if self.cache_service is None:
            return
        await self.cache_service.invalidate_user(user_id)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def create(self, user_id: uuid.UUID, *, title: str | None = None) -> Conversation:
        """Start a new conversation.

        Args:
            user_id: Owner of the new thread.
            title: Title to use. Defaults to the standard placeholder.

        Returns:
            The persisted conversation.
        """
        conversation = await self.conversations.create(
            user_id=user_id, title=(title or DEFAULT_CONVERSATION_TITLE).strip()
        )
        await self.invalidate(user_id)
        self.log.info("Started conversation {} for account {}", conversation.id, user_id)
        return conversation

    async def get_owned(self, conversation_id: uuid.UUID, user_id: uuid.UUID) -> Conversation:
        """Return a conversation belonging to ``user_id``.

        Args:
            conversation_id: Thread to load.
            user_id: Expected owner.

        Returns:
            The conversation.

        Raises:
            ConversationNotFoundError: If it is missing or owned by someone else.
        """
        conversation = await self.conversations.get_for_user(conversation_id, user_id)
        if conversation is None:
            raise ConversationNotFoundError()
        return conversation

    async def resolve_or_create(
        self,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        *,
        title: str | None = None,
        first_message: str | None = None,
    ) -> tuple[Conversation, bool]:
        """Return the conversation to continue, creating one when needed.

        Args:
            user_id: Owner of the thread.
            conversation_id: Thread to continue, or ``None`` to start a new one.
            title: Explicit title for a new thread.
            first_message: Message used to derive a title when none is given.

        Returns:
            The conversation and whether it was created by this call.

        Raises:
            ConversationNotFoundError: If a named thread is missing or owned by
                someone else.
        """
        if conversation_id is not None:
            return await self.get_owned(conversation_id, user_id), False

        derived = title or self.title_from_message(first_message)
        return await self.create(user_id, title=derived), True

    def title_from_message(self, message: str | None) -> str:
        """Derive a conversation title from its opening message.

        Args:
            message: The first user message, if any.

        Returns:
            A trimmed single-line title, or the standard placeholder.
        """
        if not message or not message.strip():
            return DEFAULT_CONVERSATION_TITLE
        single_line = " ".join(message.split())
        return truncate(single_line, self.settings.CHAT_TITLE_LENGTH)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    async def list_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        archived: bool | None = None,
        pinned: bool | None = None,
    ) -> Page[Conversation]:
        """Return a page of a user's conversations, pinned first.

        Args:
            user_id: Owner whose threads to list.
            params: Validated pagination parameters.
            archived: Keep only archived or unarchived threads. ``None`` keeps
                both, which is what a caller asking for "everything" means.
            pinned: Keep only pinned or unpinned threads.

        Returns:
            A page of conversations.
        """
        return await self.conversations.list_by_activity(
            user_id, params, archived=archived, pinned=pinned
        )

    async def search_for_user(
        self, user_id: uuid.UUID, term: str, params: PaginationParams
    ) -> Page[Conversation]:
        """Return a page of the user's conversations matching a term.

        Args:
            user_id: Owner whose threads to search.
            term: Free-text term matched against the title.
            params: Validated pagination parameters.

        Returns:
            A page of matching conversations.
        """
        return await self.conversations.search_for_user(user_id, term, params)

    async def message_counts(self, conversation_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Return the message count of each given conversation."""
        return await self.conversations.message_counts(conversation_ids)

    # ------------------------------------------------------------------
    # Mutations
    # ------------------------------------------------------------------
    async def rename(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID, title: str
    ) -> Conversation:
        """Give a conversation a new title.

        Args:
            conversation_id: Thread to rename.
            user_id: Expected owner.
            title: The new title.

        Returns:
            The renamed conversation.

        Raises:
            ConversationNotFoundError: If it is missing or owned by someone else.
        """
        conversation = await self.get_owned(conversation_id, user_id)
        renamed = await self.conversations.rename(
            conversation, sanitize_text(title, max_length=CONVERSATION_TITLE_MAX_LENGTH)
        )
        await self.invalidate(user_id)
        self.log.info("Renamed conversation {}", conversation_id)
        return renamed

    async def record_exchange(
        self,
        conversation: Conversation,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        model: str | None,
        when: datetime | None = None,
    ) -> Conversation:
        """Add an exchange's usage to a conversation's running totals.

        Args:
            conversation: Thread the exchange belongs to.
            prompt_tokens: Tokens consumed by the prompt.
            completion_tokens: Tokens produced by the model.
            model: Model that produced the reply.
            when: Activity timestamp. Defaults to now (UTC).

        Returns:
            The updated conversation.
        """
        await self.invalidate(conversation.user_id)
        return await self.conversations.record_exchange(
            conversation,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model=model,
            when=when,
        )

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
        return await self.conversations.touch(conversation, when=when)

    async def set_pinned(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID, *, pinned: bool
    ) -> Conversation:
        """Pin or unpin a conversation.

        Args:
            conversation_id: Thread to update.
            user_id: Expected owner.
            pinned: Whether it should be pinned.

        Returns:
            The updated conversation.

        Raises:
            ConversationNotFoundError: If it is missing or owned by someone else.
        """
        conversation = await self.get_owned(conversation_id, user_id)
        updated = await self.conversations.set_pinned(conversation, pinned=pinned)
        await self.invalidate(user_id)
        self.log.info("{} conversation {}", "Pinned" if pinned else "Unpinned", conversation_id)
        return updated

    async def set_archived(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID, *, archived: bool
    ) -> Conversation:
        """Archive a conversation, or restore it.

        Archiving hides a thread from the default listing without deleting it —
        the middle ground between keeping a finished conversation in the way
        and losing it.

        Args:
            conversation_id: Thread to update.
            user_id: Expected owner.
            archived: Whether it should be archived.

        Returns:
            The updated conversation.

        Raises:
            ConversationNotFoundError: If it is missing or owned by someone else.
        """
        conversation = await self.get_owned(conversation_id, user_id)
        updated = await self.conversations.set_archived(conversation, archived=archived)
        await self.invalidate(user_id)
        self.log.info("{} conversation {}", "Archived" if archived else "Restored", conversation_id)
        return updated

    async def state_counts(self, user_id: uuid.UUID) -> dict[str, int]:
        """Return how many of a user's conversations are archived and pinned."""
        return await self.conversations.count_by_state(user_id)

    async def delete(self, conversation_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Delete a conversation and, by cascade, its messages.

        Args:
            conversation_id: Thread to delete.
            user_id: Expected owner.

        Raises:
            ConversationNotFoundError: If it is missing or owned by someone else.
        """
        conversation = await self.get_owned(conversation_id, user_id)
        await self.conversations.delete(conversation)
        await self.invalidate(user_id)
        self.log.info("Deleted conversation {}", conversation_id)

    async def delete_all(self, user_id: uuid.UUID) -> int:
        """Delete every conversation a user owns.

        Args:
            user_id: Owner whose threads to clear.

        Returns:
            The number of conversations deleted.
        """
        removed = await self.conversations.delete_all_for_user(user_id)
        await self.invalidate(user_id)
        self.log.info("Deleted {} conversation(s) for account {}", removed, user_id)
        return removed

    async def total_tokens(self, user_id: uuid.UUID) -> int:
        """Return the tokens a user has consumed across all conversations."""
        return await self.conversations.total_tokens_for_user(user_id)

    # ------------------------------------------------------------------
    # Presentation
    # ------------------------------------------------------------------
    @staticmethod
    def to_response(conversation: Conversation, *, message_count: int = 0) -> ConversationResponse:
        """Render a conversation for the API.

        Args:
            conversation: Thread to render.
            message_count: Number of messages it holds.

        Returns:
            The response model.
        """
        return ConversationResponse(
            id=conversation.id,
            user_id=conversation.user_id,
            title=conversation.title,
            model=conversation.model,
            message_count=message_count,
            usage=TokenUsageResponse(
                prompt_tokens=conversation.prompt_tokens,
                completion_tokens=conversation.completion_tokens,
                total_tokens=conversation.total_tokens,
            ),
            last_message_at=conversation.last_message_at,
            is_pinned=conversation.is_pinned,
            is_archived=conversation.is_archived,
            archived_at=conversation.archived_at,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
        )


__all__ = ["ConversationService"]
