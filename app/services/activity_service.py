"""The activity timeline.

An audit record of what an account did, when, and from where. Written from
background tasks for the same reason notifications are: recording that
something happened must never fail the thing itself, and must never slow it
down.

The timeline is **append-only** from the application's side. A user may erase
their own history wholesale, but nothing edits an entry in place — a record
that can be quietly rewritten is not an audit trail.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from fastapi import Request

from app.common.enums import ActivityType
from app.core.config import Settings
from app.core.constants import (
    ACTIVITY_DESCRIPTION_MAX_LENGTH,
    ACTIVITY_TITLE_MAX_LENGTH,
    USER_AGENT_MAX_LENGTH,
)
from app.models.activity import Activity
from app.repositories.platform_repository import ActivityRepository
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService


class ActivityService(BaseService):
    """Records and reads what an account has done."""

    def __init__(
        self,
        activities: ActivityRepository,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the timeline repository.

        Args:
            activities: Repository over the timeline.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=activities.session, config=config)
        self.activities = activities

    async def record(
        self,
        *,
        user_id: uuid.UUID,
        activity_type: ActivityType,
        title: str,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> Activity | None:
        """Append an entry to an account's timeline.

        Swallows every failure. A timeline that cannot be written is a degraded
        audit trail, not a failed request — the action it describes already
        happened, and raising here would undo it.

        Args:
            user_id: Account that acted.
            activity_type: What kind of action it was.
            title: Short human-readable summary.
            description: Optional longer explanation.
            metadata: Structured context about the action.
            ip_address: Address the request came from.
            user_agent: Client that made it.

        Returns:
            The persisted entry, or ``None`` when it could not be written.
        """
        try:
            return await self.activities.create(
                user_id=user_id,
                activity_type=activity_type,
                title=title[:ACTIVITY_TITLE_MAX_LENGTH],
                description=(
                    description[:ACTIVITY_DESCRIPTION_MAX_LENGTH] if description else None
                ),
                payload=metadata or {},
                ip_address=ip_address,
                user_agent=user_agent[:USER_AGENT_MAX_LENGTH] if user_agent else None,
            )
        except Exception:
            self.log.opt(exception=True).warning(
                "Could not record {} activity for account {}", activity_type.value, user_id
            )
            return None

    async def list_for_user(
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
            A page of entries.
        """
        return await self.activities.paginate_for_user(user_id, params, activity_type=activity_type)

    async def recent(self, user_id: uuid.UUID, *, limit: int) -> Sequence[Activity]:
        """Return an account's most recent actions.

        Args:
            user_id: Account to inspect.
            limit: Largest number of entries to return.

        Returns:
            The newest entries first.
        """
        return await self.activities.recent_for_user(user_id, limit=limit)

    async def clear(self, user_id: uuid.UUID) -> int:
        """Erase an account's timeline.

        Args:
            user_id: Account whose timeline is erased.

        Returns:
            The number of entries removed.
        """
        removed = await self.activities.clear_for_user(user_id)
        self.log.info("Cleared {} activity entries for account {}", removed, user_id)
        return removed


def client_address(request: Request, *, trust_proxy: bool = False) -> str | None:
    """Return the address a request came from.

    ``X-Forwarded-For`` is only consulted when the deployment says it sits
    behind a proxy it trusts. Reading it unconditionally would let any caller
    write whatever address they liked into the audit trail, which is worse than
    recording the proxy's own address.

    Args:
        request: The inbound request.
        trust_proxy: Whether forwarded headers may be believed.

    Returns:
        The client address, or ``None`` when it cannot be determined.
    """
    if trust_proxy:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            # The left-most entry is the original client; the rest are proxies.
            return forwarded.split(",")[0].strip() or None

    return request.client.host if request.client else None


__all__ = ["ActivityService", "client_address"]
