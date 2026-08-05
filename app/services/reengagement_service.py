"""Bringing people back: the weekly digest and the two idle nudges.

These are the only messages Queryly sends that nobody asked for, which makes
restraint the whole design. Four guards, and a message goes out only if it
passes all of them:

1. **Preference.** The account has email updates switched on.
2. **Verified.** The address has been confirmed. Mailing an unconfirmed address
   is how a sender's reputation is destroyed, because it may not be theirs.
3. **Cooldown.** Nothing of this kind has been sent for a fortnight.
4. **Batch cap.** One run contacts at most a few hundred people, so a
   misconfigured cron cannot mail the entire user base in a loop.

On "session end". A browser cannot reliably report a closed tab — ``unload``
does not fire on mobile, and a message on every close would be spam. So the
signal is *absence*: ``last_active_at`` is stamped as the user works, and a
nudge is considered only once they have been gone long enough. That is why
this runs as a scheduled job rather than an endpoint the frontend calls.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update

from app.common.enums import EmailType, ListingType, PropertyStatus
from app.core.config import Settings
from app.models.property import Property
from app.models.user import User
from app.models.user_settings import UserSettings
from app.repositories.email_repository import EmailLogRepository
from app.repositories.property_repository import PropertyRepository
from app.services.base import BaseService
from app.services.email_service import EmailService, Recipient
from app.utils.datetime_utils import utc_now

#: Listings shown in a nudge. Enough to be worth opening, few enough that the
#: message stays short.
_NUDGE_LISTINGS = 3
#: Listings per section of the weekly digest.
_DIGEST_LISTINGS = 4


@dataclass(slots=True)
class CampaignResult:
    """What one run of a re-engagement job did.

    Attributes:
        campaign: Which message was being sent.
        considered: Accounts that matched the idleness criterion.
        sent: Messages handed to the transport.
        skipped: Accounts passed over, by reason.
    """

    campaign: str
    considered: int = 0
    sent: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        """Count one account passed over."""
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def as_dict(self) -> dict[str, Any]:
        """Return the result in the shape the API reports it."""
        return {
            "campaign": self.campaign,
            "considered": self.considered,
            "sent": self.sent,
            "skipped": self.skipped,
        }


class ReengagementService(BaseService):
    """Runs the weekly digest and the two idle nudges."""

    def __init__(
        self,
        *,
        emails: EmailService,
        logs: EmailLogRepository,
        properties: PropertyRepository,
        config: Settings | None = None,
    ) -> None:
        """Bind the collaborators a campaign needs.

        Args:
            emails: Service that sends and records each message.
            logs: Repository the cooldown is read from.
            properties: Catalogue the recommendations come from.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=logs.session, config=config)
        self.emails = emails
        self.logs = logs
        self.properties = properties

    # ------------------------------------------------------------------
    # Campaigns
    # ------------------------------------------------------------------
    async def run_come_back(self, *, limit: int | None = None) -> CampaignResult:
        """Nudge people who have been away for a day or so.

        Args:
            limit: Largest number of accounts to contact.

        Returns:
            What the run did.
        """
        idle_since = utc_now() - timedelta(hours=self.settings.COME_BACK_AFTER_HOURS)
        # Bounded at the far end too: somebody gone a fortnight is not "coming
        # back from a session", they are the miss-you campaign's problem, and
        # sending both would be two emails for one absence.
        active_since = utc_now() - timedelta(days=self.settings.MISS_YOU_AFTER_DAYS)

        return await self._run(
            EmailType.COME_BACK,
            idle_before=idle_since,
            idle_after=active_since,
            limit=limit,
        )

    async def run_miss_you(self, *, limit: int | None = None) -> CampaignResult:
        """Nudge people who have been away for a week or more.

        Args:
            limit: Largest number of accounts to contact.

        Returns:
            What the run did.
        """
        idle_since = utc_now() - timedelta(days=self.settings.MISS_YOU_AFTER_DAYS)
        return await self._run(EmailType.MISS_YOU, idle_before=idle_since, limit=limit)

    async def run_weekly_digest(self, *, limit: int | None = None) -> CampaignResult:
        """Send the weekly digest to everyone who wants it.

        Unlike the nudges this does not care how long somebody has been away —
        it goes to active users too, which is the point of a digest.

        Args:
            limit: Largest number of accounts to contact.

        Returns:
            What the run did.
        """
        return await self._run(EmailType.WEEKLY_RECOMMENDATIONS, limit=limit)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _run(
        self,
        email_type: EmailType,
        *,
        idle_before: datetime | None = None,
        idle_after: datetime | None = None,
        limit: int | None = None,
    ) -> CampaignResult:
        """Select recipients, apply every guard, and send.

        Args:
            email_type: Which message to send.
            idle_before: Only contact accounts last active at or before this.
            idle_after: Only contact accounts last active at or after this.
            limit: Largest number of accounts to contact.

        Returns:
            What the run did.
        """
        result = CampaignResult(campaign=email_type.value)
        capped = min(
            limit or self.settings.REENGAGEMENT_BATCH_LIMIT, self.settings.REENGAGEMENT_BATCH_LIMIT
        )

        candidates = await self._candidates(
            idle_before=idle_before, idle_after=idle_after, limit=capped
        )
        result.considered = len(candidates)
        if not candidates:
            return result

        # One query for the whole batch rather than one per candidate.
        cooldown_since = utc_now() - timedelta(days=self.settings.REENGAGEMENT_COOLDOWN_DAYS)
        recently_contacted = await self.logs.recipients_contacted_since(email_type, cooldown_since)

        for user, preferences in candidates:
            if user.id in recently_contacted:
                result.skip("cooldown")
                continue
            if preferences is not None and not preferences.notifications_enabled:
                result.skip("opted_out")
                continue

            listings = await self._listings_for(user, email_type)
            if not listings:
                # A digest with nothing in it is worse than no digest.
                result.skip("nothing_to_show")
                continue

            recipient = Recipient(
                email=user.email, name=user.first_name or user.full_name, user_id=user.id
            )
            await self._send(email_type, recipient, listings, city=user.city)
            result.sent += 1

        self.log.info(
            "Re-engagement run {}: considered={} sent={} skipped={}",
            email_type.value,
            result.considered,
            result.sent,
            result.skipped,
        )
        return result

    async def _candidates(
        self,
        *,
        idle_before: datetime | None,
        idle_after: datetime | None,
        limit: int,
    ) -> Sequence[tuple[User, UserSettings | None]]:
        """Return the accounts eligible for a campaign, with their settings.

        The settings row is fetched in the same query rather than per account:
        a batch of two hundred would otherwise be two hundred extra round
        trips to read one boolean.

        Args:
            idle_before: Only accounts last active at or before this.
            idle_after: Only accounts last active at or after this.
            limit: Largest number to return.

        Returns:
            Eligible accounts paired with their settings, longest-idle first.
        """
        statement = (
            select(User, UserSettings)
            .outerjoin(UserSettings, UserSettings.user_id == User.id)
            .where(
                User.is_active.is_(True),
                User.deleted_at.is_(None),
                # Never mail an unconfirmed address: it may not belong to the
                # person who typed it, and doing so is how a sending domain
                # gets blacklisted.
                User.is_verified.is_(True),
            )
        )
        if idle_before is not None:
            statement = statement.where(
                User.last_active_at.is_not(None), User.last_active_at <= idle_before
            )
        if idle_after is not None:
            statement = statement.where(User.last_active_at >= idle_after)

        statement = statement.order_by(User.last_active_at.asc().nullslast()).limit(limit)
        rows = (await self.session.execute(statement)).all()
        return [(row[0], row[1]) for row in rows]

    async def _listings_for(self, user: User, email_type: EmailType) -> list[dict[str, Any]]:
        """Return the listings to show one recipient.

        Biased to the user's own city when they have one on file, because a
        recommendation for a city they have never mentioned is noise.

        Args:
            user: Who the message is for.
            email_type: Which message it is.

        Returns:
            Rendered listing cards, newest first.
        """
        count = (
            _DIGEST_LISTINGS if email_type is EmailType.WEEKLY_RECOMMENDATIONS else _NUDGE_LISTINGS
        )
        listings = await self._newest(city=user.city, limit=count)
        if not listings and user.city:
            # Nothing in their city — fall back to the catalogue at large
            # rather than sending an empty message.
            listings = await self._newest(city=None, limit=count)
        return [self._card(item) for item in listings]

    async def _newest(self, *, city: str | None, limit: int) -> Sequence[Property]:
        """Return the most recently listed available properties."""
        statement = select(Property).where(Property.status == PropertyStatus.AVAILABLE)
        if city:
            statement = statement.where(Property.city == city)
        statement = statement.order_by(Property.created_at.desc()).limit(limit)
        return (await self.session.execute(statement)).scalars().all()

    async def _send(
        self,
        email_type: EmailType,
        recipient: Recipient,
        listings: list[dict[str, Any]],
        *,
        city: str | None,
    ) -> None:
        """Hand one message to the email service."""
        if email_type is EmailType.WEEKLY_RECOMMENDATIONS:
            await self.emails.send_weekly_recommendations(
                recipient,
                sections=[{"title": "New this week", "items": listings}],
                city=city,
            )
        elif email_type is EmailType.COME_BACK:
            await self.emails.send_come_back_email(recipient, properties=listings)
        else:
            await self.emails.send_miss_you_email(recipient, properties=listings)

    def _card(self, listing: Property) -> dict[str, Any]:
        """Render one listing as the card a template expects."""
        rooms = f"{listing.bedrooms} bed" if listing.bedrooms else None
        suffix = "/month" if listing.listing_type is ListingType.RENT else ""
        return {
            "title": listing.title,
            "location": f"{listing.area}, {listing.city}",
            "price": f"{listing.currency} {listing.price:,.0f}{suffix}",
            "meta": rooms,
            "url": f"{self.settings.FRONTEND_URL}/properties/{listing.id}",
            "thumbnail": listing.thumbnail,
        }


async def touch_last_active(session: Any, user_id: uuid.UUID) -> None:
    """Stamp an account as active now.

    Written with a direct ``UPDATE`` rather than through the ORM: this runs on
    the hot path of every authenticated request, and loading the row to change
    one column would double the cost of doing so.

    Args:
        session: Database session.
        user_id: Account that just did something.
    """
    await session.execute(
        update(User)
        .where(User.id == user_id)
        .values(last_active_at=utc_now())
        .execution_options(synchronize_session=False)
    )


__all__ = ["CampaignResult", "ReengagementService", "touch_last_active"]
