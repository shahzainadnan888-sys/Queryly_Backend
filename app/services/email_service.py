"""Composing, sending and recording every message Queryly sends.

One function per message. Each renders its template, records the attempt and
hands the result to the configured transport — so a caller names *what
happened* ("a booking was confirmed") and never a template, a subject line or a
provider.

**Sending never raises.** Every one of these is a side effect of something the
user has already done: the account exists, the booking is made, the ticket is
raised. Losing that because a mail server was briefly unreachable would be the
wrong trade, so a failure is recorded and swallowed. Callers who need to know
can read the returned :class:`~app.models.email_log.EmailLog`.

**Preferences are honoured for optional mail only.** A weekly digest is
suppressed when the user has switched email off; a password reset and a login
alert are not, because they are security notices rather than marketing.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from app.common.enums import (
    OPTIONAL_EMAIL_TYPES,
    EmailStatus,
    EmailType,
)
from app.core.config import Settings
from app.core.constants import OTP_TTL_MINUTES, PASSWORD_RESET_TTL_MINUTES
from app.models.email_log import EmailLog
from app.repositories.email_repository import EmailLogRepository
from app.services.base import BaseService
from app.services.email_renderer import EmailRenderer, get_email_renderer
from app.services.email_transport import EmailTransport, get_email_transport

#: Subject lines, in one place so the wording is not scattered across the
#: service and cannot drift between the send and the log.
SUBJECTS: dict[EmailType, str] = {
    EmailType.VERIFICATION_OTP: "Verify your Queryly account",
    EmailType.WELCOME: "Welcome to Queryly",
    EmailType.PASSWORD_RESET: "Reset Your Queryly Password",
    EmailType.LOGIN_ALERT: "New sign-in to your Queryly account",
    EmailType.BOOKING_CONFIRMATION: "Your Property Booking is Confirmed",
    EmailType.BOOKING_CANCELLED: "Your property booking was cancelled",
    EmailType.BOOKING_STATUS: "Update on your property booking",
    EmailType.CONTACT_OWNER: "New enquiry about your property",
    EmailType.SUPPORT_TICKET: "Your Queryly support ticket has been received",
    #: The reference is appended per send; this is what is recorded when a
    #: caller does not supply one.
    EmailType.SUPPORT_TICKET_ADMIN: "New Queryly Support Ticket",
    EmailType.SUPPORT_REPLY: "Queryly support has replied",
    EmailType.WEEKLY_RECOMMENDATIONS: "New properties picked for you",
    EmailType.COME_BACK: "Come Back Soon 👋",
    EmailType.MISS_YOU: "We Miss You ❤️",
}

#: Which template renders which message.
TEMPLATES: dict[EmailType, str] = {
    EmailType.VERIFICATION_OTP: "verify_email.html",
    EmailType.WELCOME: "welcome.html",
    EmailType.PASSWORD_RESET: "password_reset.html",
    EmailType.LOGIN_ALERT: "login_alert.html",
    EmailType.BOOKING_CONFIRMATION: "booking_confirmation.html",
    EmailType.BOOKING_CANCELLED: "booking_cancelled.html",
    EmailType.BOOKING_STATUS: "booking_status.html",
    EmailType.CONTACT_OWNER: "contact_owner.html",
    EmailType.SUPPORT_TICKET: "support_ticket_created.html",
    EmailType.SUPPORT_TICKET_ADMIN: "support_ticket_admin.html",
    EmailType.SUPPORT_REPLY: "support_reply.html",
    EmailType.WEEKLY_RECOMMENDATIONS: "weekly_recommendation.html",
    EmailType.COME_BACK: "come_back.html",
    EmailType.MISS_YOU: "come_back.html",
}


#: What the welcome message says Queryly does, as ``(icon, title, body)``. Here
#: rather than in the template because it is copy about the product, and the
#: template's job is layout.
WELCOME_FEATURES: tuple[tuple[str, str, str], ...] = (
    (
        "💬",
        "Ask in plain language",
        "Describe what you are after and the assistant works out the rest.",
    ),
    (
        "🌐",
        "Answers from the live web",
        "It searches when a question needs something newer than it knows.",
    ),
    (
        "📍",
        "Real places, on a real map",
        "Find what is nearby, with directions and opening details.",
    ),
    (
        "🏠",
        "Property search built in",
        "Browse listings, save the good ones and book a viewing.",
    ),
)


@dataclass(frozen=True, slots=True)
class Recipient:
    """Who a message is going to.

    Carried instead of a ``User`` so that a message can be addressed to
    somebody who has no account — a property owner receiving an enquiry.

    Attributes:
        email: Address to deliver to.
        name: Name to greet them by, when one is known.
        user_id: Account the address belongs to, when it belongs to one.
    """

    email: str
    name: str | None = None
    user_id: uuid.UUID | None = None


class EmailService(BaseService):
    """Sends every message the platform sends, and records each attempt."""

    def __init__(
        self,
        logs: EmailLogRepository,
        *,
        client: EmailTransport | None = None,
        renderer: EmailRenderer | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the log, the transport and the renderer.

        Args:
            logs: Repository recording every attempt.
            client: Transport. Defaults to the one the configured provider
                selects — Mailjet when it has credentials, Resend otherwise.
            renderer: Template renderer. Defaults to the shared one.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=logs.session, config=config)
        self.logs = logs
        self.client = client or get_email_transport(config)
        self.renderer = renderer or get_email_renderer(config)

    # ------------------------------------------------------------------
    # Account lifecycle
    # ------------------------------------------------------------------
    async def send_verification_otp(self, recipient: Recipient, *, code: str) -> EmailLog:
        """Send the six-digit code that confirms an email address.

        Args:
            recipient: Who to send it to.
            code: The code. It reaches the template and nothing else — not the
                log row, not the metadata, not a log line. The whole point of
                storing only its digest would be lost if it were written down
                on the way past.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.VERIFICATION_OTP,
            recipient,
            context={
                "name": recipient.name,
                "code": code,
                "expires_minutes": OTP_TTL_MINUTES,
            },
        )

    async def send_welcome_email(self, recipient: Recipient) -> EmailLog:
        """Welcome an account whose address has just been confirmed.

        Args:
            recipient: Who to welcome.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.WELCOME,
            recipient,
            context={
                "name": recipient.name,
                "features": WELCOME_FEATURES,
                "dashboard_url": self._url("/dashboard"),
            },
        )

    async def send_password_reset(self, recipient: Recipient, *, token: str) -> EmailLog:
        """Send a password-reset link.

        Args:
            recipient: Who to send it to.
            token: The reset token, rendered into the link and never logged.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.PASSWORD_RESET,
            recipient,
            context={
                "name": recipient.name,
                "reset_url": self._url(f"/reset-password?token={token}"),
                "expires_minutes": PASSWORD_RESET_TTL_MINUTES,
            },
        )

    async def send_login_alert(
        self,
        recipient: Recipient,
        *,
        login_time: str,
        browser: str,
        operating_system: str,
        location: str | None,
        ip_address: str | None,
    ) -> EmailLog:
        """Warn that an account was signed in to from an unfamiliar device.

        Args:
            recipient: Who to warn.
            login_time: When, already formatted for a human.
            browser: Browser as parsed from the user agent.
            operating_system: Operating system as parsed from the user agent.
            location: Approximate location, when it could be determined.
            ip_address: Address the sign-in came from.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.LOGIN_ALERT,
            recipient,
            context={
                "name": recipient.name,
                "login_time": login_time,
                "browser": browser,
                "operating_system": operating_system,
                "location": location or "Unknown",
                "ip_address": ip_address or "Unknown",
                "security_url": self._url("/settings/security"),
            },
        )

    # ------------------------------------------------------------------
    # Bookings
    # ------------------------------------------------------------------
    async def send_booking_confirmation(
        self,
        recipient: Recipient,
        *,
        booking_reference: str,
        booking_id: uuid.UUID,
        property_title: str,
        property_address: str,
        price: str,
        visit_date: str,
        visit_time: str,
        status: str,
        owner_name: str | None,
        owner_phone: str | None,
        latitude: Decimal | float | None = None,
        longitude: Decimal | float | None = None,
    ) -> EmailLog:
        """Confirm a booked viewing.

        Args:
            recipient: Who booked it.
            booking_reference: Short reference shown to the customer.
            booking_id: Identifier the details link points at.
            property_title: Headline of the listing.
            property_address: Street address.
            price: Price, already formatted with its currency.
            visit_date: Local date, already formatted.
            visit_time: Local time, already formatted.
            status: Lifecycle state, already formatted.
            owner_name: Agent or owner to meet.
            owner_phone: Their contact number.
            latitude: Latitude, for the map link.
            longitude: Longitude, for the map link.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.BOOKING_CONFIRMATION,
            recipient,
            context={
                "name": recipient.name,
                "booking_reference": booking_reference,
                "property_title": property_title,
                "property_address": property_address,
                "price": price,
                "visit_date": visit_date,
                "visit_time": visit_time,
                "status": status,
                "owner_name": owner_name,
                "owner_phone": owner_phone,
                "map_url": map_link(latitude, longitude),
                "booking_url": self._url(f"/visits/{booking_id}"),
            },
            metadata={"booking_id": str(booking_id)},
        )

    async def send_booking_cancelled(
        self,
        recipient: Recipient,
        *,
        booking_reference: str,
        property_id: uuid.UUID,
        property_title: str,
        visit_date: str,
        visit_time: str,
        reason: str | None = None,
    ) -> EmailLog:
        """Tell a customer their viewing was cancelled.

        Args:
            recipient: Who booked it.
            booking_reference: Short reference.
            property_id: Listing, so they can book another time.
            property_title: Headline of the listing.
            visit_date: Local date it was booked for.
            visit_time: Local time it was booked for.
            reason: Why it was cancelled, when one was given.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.BOOKING_CANCELLED,
            recipient,
            context={
                "name": recipient.name,
                "booking_reference": booking_reference,
                "property_title": property_title,
                "visit_date": visit_date,
                "visit_time": visit_time,
                "reason": reason,
                "property_url": self._url(f"/properties/{property_id}"),
            },
            metadata={"property_id": str(property_id)},
        )

    async def send_booking_status(
        self,
        recipient: Recipient,
        *,
        booking_reference: str,
        booking_id: uuid.UUID,
        property_title: str,
        visit_date: str,
        visit_time: str,
        status: str,
        headline: str,
        message: str | None = None,
        tone: str = "info",
    ) -> EmailLog:
        """Report a change to a booking's state.

        Args:
            recipient: Who booked it.
            booking_reference: Short reference.
            booking_id: Identifier the details link points at.
            property_title: Headline of the listing.
            visit_date: Local date.
            visit_time: Local time.
            status: New state, already formatted.
            headline: Heading for the message.
            message: Optional callout body.
            tone: Callout tone — ``info``, ``success``, ``warning`` or ``danger``.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.BOOKING_STATUS,
            recipient,
            context={
                "name": recipient.name,
                "booking_reference": booking_reference,
                "property_title": property_title,
                "visit_date": visit_date,
                "visit_time": visit_time,
                "status": status,
                "headline": headline,
                "message": message,
                "tone": tone,
                "booking_url": self._url(f"/visits/{booking_id}"),
            },
            metadata={"booking_id": str(booking_id), "status": status},
        )

    # ------------------------------------------------------------------
    # Support and enquiries
    # ------------------------------------------------------------------
    async def send_contact_owner(
        self,
        recipient: Recipient,
        *,
        sender_name: str,
        sender_contact: str,
        property_id: uuid.UUID,
        property_title: str,
        property_address: str,
        message: str,
    ) -> EmailLog:
        """Pass an enquiry to a property's owner or agent.

        Args:
            recipient: The owner. Usually has no Queryly account, which is why
                :class:`Recipient` carries an address rather than a user.
            sender_name: Who is asking.
            sender_contact: How to reach them.
            property_id: Listing being asked about.
            property_title: Headline of the listing.
            property_address: Street address.
            message: What the enquirer wrote.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.CONTACT_OWNER,
            recipient,
            context={
                "owner_name": recipient.name,
                "sender_name": sender_name,
                "sender_contact": sender_contact,
                "property_title": property_title,
                "property_address": property_address,
                "message": message,
                "reply_url": f"mailto:{sender_contact}",
            },
            metadata={"property_id": str(property_id)},
        )

    async def send_support_ticket_confirmation(
        self,
        recipient: Recipient,
        *,
        ticket_number: str,
        ticket_id: uuid.UUID,
        subject_line: str,
        category: str,
        status: str,
        message: str,
        created_at: str,
    ) -> EmailLog:
        """Acknowledge a newly raised support ticket to the person who raised it.

        Args:
            recipient: Who raised it.
            ticket_number: Reference to quote.
            ticket_id: Identifier the link points at.
            subject_line: The ticket's subject.
            category: Its category, already formatted.
            status: Its status, already formatted.
            message: What the customer wrote, echoed back so they know the
                whole thing arrived.
            created_at: When it was raised, already formatted for a human.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.SUPPORT_TICKET,
            recipient,
            context={
                "name": recipient.name,
                "ticket_number": ticket_number,
                "subject_line": subject_line,
                "category": category,
                "status": status,
                "message": message,
                "created_at": created_at,
                "ticket_url": self._url(f"/support/tickets/{ticket_id}"),
            },
            metadata={"ticket_id": str(ticket_id), "ticket_number": ticket_number},
        )

    async def send_support_ticket_notification_to_admin(
        self,
        recipient: Recipient,
        *,
        ticket_number: str,
        ticket_id: uuid.UUID,
        subject_line: str,
        category: str,
        priority: str,
        status: str,
        message: str,
        created_at: str,
        user_name: str,
        user_email: str,
    ) -> EmailLog:
        """Tell the support inbox a ticket was raised.

        Addressed through ``recipient`` rather than read from settings here, so
        that the one caller who decides where support mail goes is the one that
        also decides whether to send it at all.

        Args:
            recipient: The support inbox.
            ticket_number: Reference to quote.
            ticket_id: Identifier the link points at.
            subject_line: The ticket's subject.
            category: Its category, already formatted.
            priority: Its priority, already formatted.
            status: Its status, already formatted.
            message: What the customer wrote, in full.
            created_at: When it was raised, already formatted for a human.
            user_name: Who raised it.
            user_email: Their registered address, so an agent can reply.

        Returns:
            The delivery record.
        """
        reply_subject = quote(f"Re: [{ticket_number}] {subject_line}")
        return await self._dispatch(
            EmailType.SUPPORT_TICKET_ADMIN,
            recipient,
            subject=f"New Queryly Support Ticket — {ticket_number}",
            context={
                "ticket_number": ticket_number,
                "subject_line": subject_line,
                "category": category,
                "priority": priority,
                "status": status,
                "message": message,
                "created_at": created_at,
                "user_name": user_name,
                "user_email": user_email,
                "reply_url": f"mailto:{user_email}?subject={reply_subject}",
            },
            # An agent replying from their own client is answering the
            # customer, so replies go to the customer rather than back into
            # the support inbox this was sent to.
            reply_to=user_email,
            metadata={"ticket_id": str(ticket_id), "ticket_number": ticket_number},
        )

    async def send_support_reply(
        self,
        recipient: Recipient,
        *,
        ticket_number: str,
        ticket_id: uuid.UUID,
        subject_line: str,
        category: str,
        status: str,
        reply_body: str,
        reply_author: str,
    ) -> EmailLog:
        """Tell a customer an agent has replied to their ticket.

        Args:
            recipient: Who raised the ticket.
            ticket_number: Reference to quote.
            ticket_id: Identifier the link points at.
            subject_line: The ticket's subject.
            category: Its category, already formatted.
            status: Its status, already formatted.
            reply_body: What the agent wrote.
            reply_author: Who wrote it.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.SUPPORT_REPLY,
            recipient,
            context={
                "name": recipient.name,
                "headline": "Support has replied",
                "intro": f"there is a new reply on your ticket {ticket_number}.",
                "preview": f"{reply_author} replied to {ticket_number}.",
                "ticket_number": ticket_number,
                "subject_line": subject_line,
                "category": category,
                "status": status,
                "reply_body": reply_body,
                "reply_author": reply_author,
                "ticket_url": self._url(f"/support/tickets/{ticket_id}"),
            },
            metadata={"ticket_id": str(ticket_id), "ticket_number": ticket_number},
        )

    # ------------------------------------------------------------------
    # Re-engagement
    # ------------------------------------------------------------------
    async def send_weekly_recommendations(
        self,
        recipient: Recipient,
        *,
        sections: list[dict[str, Any]],
        city: str | None = None,
    ) -> EmailLog:
        """Send the weekly digest of what is new and worth a look.

        Args:
            recipient: Who to send it to.
            sections: Groups of listings, each ``{"title": str, "items": [...]}``.
                A section missing its ``items``, or carrying an empty one, is
                dropped rather than raising: this is the only message built
                from a caller-supplied structure, and a malformed one must not
                escape as an exception. Every other send here is a side effect
                of something the user has already done, and the guarantee that
                sending cannot fail the caller has to hold for this one too.
            city: City the digest is focused on, when there is one.

        Returns:
            The delivery record.
        """
        populated = [
            {"title": section.get("title") or "", "items": list(section.get("items") or ())}
            for section in sections
            if isinstance(section, dict)
        ]
        populated = [section for section in populated if section["items"]]

        return await self._dispatch(
            EmailType.WEEKLY_RECOMMENDATIONS,
            recipient,
            context={
                "name": recipient.name,
                "sections": populated,
                "city": city,
                "properties": [item for section in populated for item in section["items"]],
                "browse_url": self._url("/properties"),
            },
        )

    async def send_come_back_email(
        self, recipient: Recipient, *, properties: list[dict[str, Any]]
    ) -> EmailLog:
        """Nudge someone who has been away for a day or so.

        Args:
            recipient: Who to nudge.
            properties: Listings to show.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.COME_BACK,
            recipient,
            context={
                "name": recipient.name,
                "headline": "Come back soon 👋",
                "intro": ("you were looking at properties on Queryly. Here is where you left off."),
                "preview": "Pick up where you left off on Queryly.",
                "list_title": "Where you left off",
                "properties": properties,
                "cta_label": "Continue exploring",
                "cta_url": self._url("/properties"),
            },
        )

    async def send_miss_you_email(
        self, recipient: Recipient, *, properties: list[dict[str, Any]]
    ) -> EmailLog:
        """Nudge someone who has been away for a week or more.

        Args:
            recipient: Who to nudge.
            properties: Listings to show.

        Returns:
            The delivery record.
        """
        return await self._dispatch(
            EmailType.MISS_YOU,
            recipient,
            context={
                "name": recipient.name,
                "headline": "We miss you ❤️",
                "intro": (
                    "it has been a while. The market has moved since you were "
                    "last here — these are worth a look."
                ),
                "preview": "New properties since you were last on Queryly.",
                "list_title": "Recommended for you",
                "properties": properties,
                "cta_label": "Continue searching",
                "cta_url": self._url("/properties"),
            },
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _dispatch(
        self,
        email_type: EmailType,
        recipient: Recipient,
        *,
        context: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        subject: str | None = None,
        reply_to: str | None = None,
    ) -> EmailLog:
        """Render, record and send one message.

        The log row is written **before** the transport is called, so a send
        that dies mid-flight leaves a record of what was attempted. Nothing
        here raises: see the module docstring.

        Args:
            email_type: Which message this is.
            recipient: Who it is for.
            context: Template variables.
            metadata: Non-sensitive context for the log. The body, the code and
                the token are deliberately never included.
            subject: Subject line, overriding the one in :data:`SUBJECTS`. For
                the few messages that carry a reference in the subject; the
                recorded subject is whichever was actually sent.
            reply_to: Address replies should go to, overriding the transport's
                default.

        Returns:
            The delivery record, whatever the outcome.
        """
        subject = subject or SUBJECTS[email_type]
        template = TEMPLATES[email_type]
        is_optional = email_type in OPTIONAL_EMAIL_TYPES

        entry = await self.logs.create(
            user_id=recipient.user_id,
            email_type=email_type,
            recipient=recipient.email,
            subject=subject,
            status=EmailStatus.PENDING,
            provider=self.settings.email_provider,
            payload={"template": template, **(metadata or {})},
        )

        try:
            message = self.renderer.render(
                template, subject=subject, context=context, is_optional=is_optional
            )
        except Exception as exc:
            # A template that will not render is a bug, not a transient
            # failure. Record it and move on rather than retrying it forever.
            self.log.opt(exception=True).error(
                "Could not render {} for {}", template, email_type.value
            )
            entry.mark_failed(f"Template {template} failed to render: {type(exc).__name__}")
            await self.session.flush()
            return entry

        outcome = await self.client.send(
            to=recipient.email,
            subject=subject,
            html=message.html,
            text=message.text,
            reply_to=reply_to,
            tags={"email_type": email_type.value},
        )

        entry.attempts = outcome.attempts
        if outcome.delivered:
            entry.mark_sent(outcome.message_id)
        elif not self.client.is_available:
            entry.mark_skipped(outcome.error or "Email delivery is disabled.")
        else:
            entry.mark_failed(outcome.error or "Delivery failed.")

        await self.session.flush()
        return entry

    def _url(self, path: str) -> str:
        """Return an absolute frontend URL for a path."""
        return f"{self.settings.FRONTEND_URL}{path}"


def map_link(latitude: Decimal | float | None, longitude: Decimal | float | None) -> str | None:
    """Return a map link for a coordinate pair, or ``None``.

    OpenStreetMap rather than a proprietary map, matching the provider the rest
    of the platform uses.

    Args:
        latitude: Latitude in decimal degrees.
        longitude: Longitude in decimal degrees.

    Returns:
        A link, or ``None`` when either coordinate is missing.
    """
    if latitude is None or longitude is None:
        return None
    return f"https://www.openstreetmap.org/?mlat={latitude}&mlon={longitude}#map=17/{latitude}/{longitude}"


def format_datetime(value: datetime, *, timezone_name: str = "UTC") -> str:
    """Format an instant for a human reading it in an email.

    Args:
        value: The instant.
        timezone_name: IANA name to present it in.

    Returns:
        A string such as ``6 August 2026 at 15:30 PKT``.
    """
    from zoneinfo import ZoneInfo

    try:
        localised = value.astimezone(ZoneInfo(timezone_name))
    except Exception:
        localised = value
    return localised.strftime("%-d %B %Y at %H:%M %Z").strip()


__all__ = [
    "SUBJECTS",
    "TEMPLATES",
    "WELCOME_FEATURES",
    "EmailService",
    "Recipient",
    "format_datetime",
    "map_link",
]
