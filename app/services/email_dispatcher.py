"""Sending email after the response has already gone out.

Every message this platform sends is queued with ``BackgroundTasks`` so that no
caller ever waits on the mail provider. That has one consequence which dictates
this whole module: **a background task runs after the request-scoped session is
closed.** ``get_db_session`` commits and disposes its session as the response
is returned, so a task holding the request's ``EmailService`` would be writing
its delivery log through a dead connection.

So a queued message opens a session of its own, builds its own service on it,
and commits independently. The alternative — sending inline — means a caller
waits on a third party's API before their booking is confirmed, and a Mailjet
outage becomes a Queryly outage.

Nothing here raises. A background task's exception surfaces long after the
response has been sent, where no caller can see it and no handler can turn it
into a status code; the only useful thing to do with one is record it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final, Protocol

from app.common.enums import EmailType
from app.core.database import db_manager
from app.core.logging import get_logger
from app.repositories.email_repository import EmailLogRepository
from app.services.email_service import EmailService, Recipient

log = get_logger(__name__)

#: Which :class:`EmailService` method sends each kind of message. Kept as a
#: table rather than a wrapper per message so that adding a template does not
#: mean adding a near-identical function here as well.
_SENDERS: Final[dict[EmailType, str]] = {
    EmailType.VERIFICATION_OTP: "send_verification_otp",
    EmailType.WELCOME: "send_welcome_email",
    EmailType.PASSWORD_RESET: "send_password_reset",
    EmailType.LOGIN_ALERT: "send_login_alert",
    EmailType.BOOKING_CONFIRMATION: "send_booking_confirmation",
    EmailType.BOOKING_CANCELLED: "send_booking_cancelled",
    EmailType.BOOKING_STATUS: "send_booking_status",
    EmailType.CONTACT_OWNER: "send_contact_owner",
    EmailType.SUPPORT_TICKET: "send_support_ticket_confirmation",
    EmailType.SUPPORT_TICKET_ADMIN: "send_support_ticket_notification_to_admin",
    EmailType.SUPPORT_REPLY: "send_support_reply",
    EmailType.WEEKLY_RECOMMENDATIONS: "send_weekly_recommendations",
    EmailType.COME_BACK: "send_come_back_email",
    EmailType.MISS_YOU: "send_miss_you_email",
}

# A name that does not resolve would only fail once the task ran — after a
# response had already told the caller their email was on its way. Checked at
# import instead, where it is a start-up failure nobody can miss.
_missing = sorted(name for name in _SENDERS.values() if not hasattr(EmailService, name))
if _missing:  # pragma: no cover - guards a typo, not a runtime condition
    raise RuntimeError(f"EmailService has no method(s): {', '.join(_missing)}")

#: Every message has a sender. A new template with no entry above would be
#: silently unsendable, so that is a start-up failure too.
_unmapped = sorted(kind.value for kind in EmailType if kind not in _SENDERS)
if _unmapped:  # pragma: no cover - guards an omission, not a runtime condition
    raise RuntimeError(f"No sender registered for email type(s): {', '.join(_unmapped)}")


class TaskQueue(Protocol):
    """Something that will run a coroutine once the response has been sent.

    Declared structurally so that a service can queue a message without
    importing FastAPI: ``BackgroundTasks`` satisfies this as it stands, and a
    test can satisfy it with a list.
    """

    def add_task(self, func: Callable[..., Any], /, *args: Any, **kwargs: Any) -> None:
        """Queue a callable to run after the response."""
        ...


async def deliver(
    email_type: EmailType,
    recipient: Recipient,
    *,
    dedupe_on: tuple[str, str] | None = None,
    **fields: Any,
) -> None:
    """Send one message on a session of its own.

    Intended to be handed to ``BackgroundTasks.add_task``, so it is called once
    the response is already on the wire.

    Args:
        email_type: Which message to send.
        recipient: Who it is for.
        dedupe_on: A ``(payload field, value)`` pair naming the record this
            message is about — ``("ticket_id", "…")``. When given, the delivery
            log is asked first whether this message has already been raised
            about that record, and a second copy is dropped. The log is the
            right place to ask: every send writes its row *before* the
            transport is called, so a duplicate is visible whatever became of
            the first attempt.
        **fields: The template arguments that message takes, matching the
            corresponding :class:`~app.services.email_service.EmailService`
            method.
    """
    try:
        async with db_manager.session() as session:
            logs = EmailLogRepository(session)
            if dedupe_on is not None:
                key, value = dedupe_on
                if await logs.exists_for_record(email_type=email_type, key=key, value=value):
                    log.info("Skipped a duplicate {} for {}={}", email_type.value, key, value)
                    return

            service = EmailService(logs)
            await getattr(service, _SENDERS[email_type])(recipient, **fields)
    except Exception:
        # Deliberately broad. This runs with no caller left to inform and no
        # handler above it: an escaping exception would be logged by Starlette
        # as an unhandled error with no indication of which message it was.
        log.opt(exception=True).error(
            "Background delivery of {} failed before it reached the transport", email_type.value
        )


def queue(
    tasks: TaskQueue | None,
    email_type: EmailType,
    recipient: Recipient,
    *,
    dedupe_on: tuple[str, str] | None = None,
    **fields: Any,
) -> None:
    """Queue one message for delivery after the response.

    A convenience over ``tasks.add_task(deliver, ...)`` that tolerates a
    missing queue, so a service can be called from a context that has no
    request behind it — a scheduled job, or a test — without branching.

    Args:
        tasks: Queue to run the send on. ``None`` skips sending entirely.
        email_type: Which message to send.
        recipient: Who it is for.
        dedupe_on: Record this message is about, as ``(field, value)``. See
            :func:`deliver`.
        **fields: Template arguments for that message.
    """
    if tasks is None:
        return
    tasks.add_task(deliver, email_type, recipient, dedupe_on=dedupe_on, **fields)


__all__ = ["Recipient", "TaskQueue", "deliver", "queue"]
