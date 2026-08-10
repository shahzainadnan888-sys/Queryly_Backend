"""Data access for the email delivery log and one-time codes."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import ClassVar

from sqlalchemy import delete, func, select, update

from app.common.enums import EmailStatus, EmailType, OtpPurpose
from app.core.security import hash_value
from app.models.email_log import EmailLog
from app.models.otp import OneTimeCode
from app.repositories.base import BaseRepository
from app.schemas.pagination import Page, PaginationParams
from app.utils.datetime_utils import utc_now


class EmailLogRepository(BaseRepository[EmailLog]):
    """Queries over what the platform has tried to send."""

    model = EmailLog
    searchable_fields: ClassVar[tuple[str, ...]] = ("recipient", "subject")
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "sent_at", "status"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "email_type",
        "status",
        "recipient",
        "created_at",
    }

    async def paginate_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        email_type: EmailType | None = None,
        status: EmailStatus | None = None,
    ) -> Page[EmailLog]:
        """Return a page of an account's delivery log, newest first.

        Args:
            user_id: Account whose log is listed.
            params: Validated pagination parameters.
            email_type: Restrict to one kind of message.
            status: Restrict to one outcome.

        Returns:
            A page of log entries.
        """
        filters: dict[str, object] = {"user_id": user_id}
        if email_type is not None:
            filters["email_type"] = email_type
        if status is not None:
            filters["status"] = status
        return await self.paginate(params, filters=filters)

    async def last_sent(self, user_id: uuid.UUID, email_type: EmailType) -> EmailLog | None:
        """Return the most recent successful send of one kind to one account.

        Backs every cooldown check: a re-engagement message is only sent when
        the last one went out long enough ago.

        Args:
            user_id: Account to check.
            email_type: Kind of message.

        Returns:
            The newest sent entry, or ``None`` when there is none.
        """
        result = await self.session.execute(
            select(EmailLog)
            .where(
                EmailLog.user_id == user_id,
                EmailLog.email_type == email_type,
                EmailLog.status == EmailStatus.SENT,
            )
            .order_by(EmailLog.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def exists_for_record(self, *, email_type: EmailType, key: str, value: str) -> bool:
        """Whether one kind of message was already raised about one record.

        Backs idempotent dispatch. A ticket created twice by a client that
        retried a request it never saw the answer to must not mail its author
        — or the support inbox — twice, and the delivery log is where that is
        already recorded: every send writes its row *before* the transport is
        called, so a duplicate is visible whatever became of the first attempt.

        Failed rows count. A send that failed has been attempted, and retrying
        it here would mean a provider outage turning into a second copy of
        every message once it cleared.

        Args:
            email_type: Kind of message.
            key: Payload field naming the record, e.g. ``"ticket_id"``.
            value: The record's identifier, as it is stored.

        Returns:
            ``True`` when such a message has already been attempted.
        """
        result = await self.session.execute(
            select(EmailLog.id)
            .where(
                EmailLog.email_type == email_type,
                EmailLog.payload[key].astext == value,
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def recipients_contacted_since(
        self, email_type: EmailType, since: datetime
    ) -> set[uuid.UUID]:
        """Return the accounts already sent one kind of message recently.

        Read once per re-engagement run and checked in memory, rather than
        querying per candidate: a batch of two hundred would otherwise be two
        hundred round trips to answer a question one query answers.

        Args:
            email_type: Kind of message.
            since: Only consider sends at or after this instant.

        Returns:
            The account identifiers already contacted.
        """
        result = await self.session.execute(
            select(EmailLog.user_id).where(
                EmailLog.email_type == email_type,
                EmailLog.created_at >= since,
                EmailLog.user_id.is_not(None),
                # A failure does not count as contact: someone whose message
                # bounced has not heard from us and should not be excluded
                # from the next run.
                EmailLog.status.in_((EmailStatus.SENT, EmailStatus.PENDING)),
            )
        )
        return {row for row in result.scalars().all() if row is not None}

    async def statistics(self, *, since: datetime | None = None) -> dict[str, int]:
        """Return delivery counts by outcome.

        Args:
            since: Only count attempts at or after this instant.

        Returns:
            A mapping of status to count, plus the total.
        """
        statement = select(EmailLog.status, func.count(EmailLog.id)).group_by(EmailLog.status)
        if since is not None:
            statement = statement.where(EmailLog.created_at >= since)

        counts = {
            status.value: int(count)
            for status, count in (await self.session.execute(statement)).all()
        }
        return {**counts, "total": sum(counts.values())}

    async def counts_by_type(self, *, since: datetime | None = None) -> dict[str, int]:
        """Return how many messages of each kind were attempted."""
        statement = select(EmailLog.email_type, func.count(EmailLog.id)).group_by(
            EmailLog.email_type
        )
        if since is not None:
            statement = statement.where(EmailLog.created_at >= since)
        return {
            email_type.value: int(count)
            for email_type, count in (await self.session.execute(statement)).all()
        }

    async def pending_retries(self, *, limit: int = 50) -> Sequence[EmailLog]:
        """Return failed sends that are worth trying again.

        Args:
            limit: Largest number to return.

        Returns:
            Failed entries, oldest first so nothing starves.
        """
        result = await self.session.execute(
            select(EmailLog)
            .where(EmailLog.status == EmailStatus.FAILED)
            .order_by(EmailLog.created_at.asc())
            .limit(limit)
        )
        return result.scalars().all()

    async def delete_older_than(self, cutoff: datetime) -> int:
        """Remove log entries older than a cutoff.

        Args:
            cutoff: Entries created before this are removed.

        Returns:
            The number of rows removed.
        """
        statement = delete(EmailLog).where(EmailLog.created_at < cutoff)
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)


class OneTimeCodeRepository(BaseRepository[OneTimeCode]):
    """Queries over issued one-time codes."""

    model = OneTimeCode
    filterable_fields: ClassVar[set[str] | None] = {"id", "user_id", "purpose", "consumed"}

    async def issue(
        self,
        *,
        user_id: uuid.UUID,
        purpose: OtpPurpose,
        code: str,
        email: str,
        ttl_minutes: int,
    ) -> OneTimeCode:
        """Record a freshly minted code.

        Args:
            user_id: Account the code is for.
            purpose: What presenting it authorises.
            code: The code; only its digest is stored.
            email: Address it confirms.
            ttl_minutes: How long it stays valid.

        Returns:
            The persisted row.
        """
        return await self.create(
            user_id=user_id,
            purpose=purpose,
            code_hash=hash_value(code),
            email=email.strip().lower(),
            expires_at=utc_now() + timedelta(minutes=ttl_minutes),
        )

    async def find_active(self, *, user_id: uuid.UUID, purpose: OtpPurpose) -> OneTimeCode | None:
        """Return the account's outstanding code for one purpose.

        Args:
            user_id: Account to check.
            purpose: What the code would authorise.

        Returns:
            The newest unconsumed, unexpired code, or ``None``.
        """
        result = await self.session.execute(
            select(OneTimeCode)
            .where(
                OneTimeCode.user_id == user_id,
                OneTimeCode.purpose == purpose,
                OneTimeCode.consumed.is_(False),
                OneTimeCode.expires_at > utc_now(),
            )
            .order_by(OneTimeCode.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def invalidate_outstanding(self, *, user_id: uuid.UUID, purpose: OtpPurpose) -> int:
        """Burn every unconsumed code an account holds for one purpose.

        Called as a new code is issued: a mailbox holding three codes must have
        exactly one that works, the newest.

        Args:
            user_id: Account whose codes are cancelled.
            purpose: Which codes to cancel.

        Returns:
            The number of codes invalidated.
        """
        statement = (
            update(OneTimeCode)
            .where(
                OneTimeCode.user_id == user_id,
                OneTimeCode.purpose == purpose,
                OneTimeCode.consumed.is_(False),
            )
            .values(consumed=True, consumed_at=utc_now())
        )
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    async def issued_since(
        self, *, user_id: uuid.UUID, purpose: OtpPurpose, since: datetime
    ) -> int:
        """Return how many codes an account has been issued recently.

        Backs the hourly cap: without it this endpoint is a way to have
        Queryly send somebody a hundred emails.

        Args:
            user_id: Account to count for.
            purpose: Which codes to count.
            since: Only count codes issued at or after this instant.

        Returns:
            The number issued.
        """
        result = await self.session.execute(
            select(func.count(OneTimeCode.id)).where(
                OneTimeCode.user_id == user_id,
                OneTimeCode.purpose == purpose,
                OneTimeCode.created_at >= since,
            )
        )
        return int(result.scalar_one())

    async def delete_expired(self) -> int:
        """Remove codes that can no longer be presented.

        Returns:
            The number of rows removed.
        """
        statement = delete(OneTimeCode).where(OneTimeCode.expires_at <= utc_now())
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)


__all__ = ["EmailLogRepository", "OneTimeCodeRepository"]
