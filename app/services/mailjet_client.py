"""The Mailjet transport.

Mailjet's own SDK — ``mailjet_rest`` — is **synchronous**: it is ``requests``
underneath, so a send called directly would block the event loop for a whole
HTTPS round trip to a third party and stall every other request the worker is
handling. Each call is therefore handed to a worker thread, which keeps the
vendor's client (and its authentication, retry and serialisation behaviour)
without paying for it in latency everywhere else.

**A 200 is not a delivery.** Mailjet's Send API v3.1 answers ``200 OK`` with a
per-message ``Status`` inside the body, and a message rejected for a bad
address or an unvalidated sender arrives that way — HTTP success, message
failure. Reading only the status code would record those as sent and leave the
delivery log claiming a message reached somebody it never reached, so the body
is what decides here.

**A 4xx is never retried.** A rejected address, an unvalidated sender or a
malformed payload will be rejected identically however many times it is
presented. Only timeouts, connection errors, 429 and 5xx are worth a second
attempt.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from app.core.config import Settings, settings
from app.core.logging import get_logger
from app.services.email_transport import SendOutcome
from app.utils.strings import mask_email

log = get_logger(__name__)

#: Statuses worth trying again. Everything else stays the caller's problem.
_RETRYABLE_STATUSES: Final[frozenset[int]] = frozenset({408, 429, 500, 502, 503, 504})

#: Mailjet error codes that mean "the sender is not yours to send from". The
#: most common failure on a new account, and one that looks like a generic 400
#: unless it is named.
_SENDER_ERROR_CODES: Final[frozenset[str]] = frozenset({"mj-0013", "mj-0004", "send-0003"})


class MailjetClient:
    """Sends messages through Mailjet's Send API v3.1."""

    def __init__(self, config: Settings | None = None) -> None:
        """Prepare the client.

        The vendor client is built lazily: a worker that never sends an email
        should not hold a session — or a credential — open for one.

        Args:
            config: Settings instance. Defaults to the global singleton.
        """
        self._settings = config or settings
        self._client: Any | None = None

    @property
    def is_available(self) -> bool:
        """Whether a credential pair is configured and sending is switched on."""
        return bool(self._settings.EMAIL_ENABLED and self._settings.mailjet_configured)

    @property
    def sender(self) -> str:
        """Return the ``From`` header, as ``Name <address>``."""
        name = self._settings.MAILJET_FROM_NAME.strip()
        address = self._settings.MAILJET_FROM_EMAIL.strip()
        return f"{name} <{address}>" if name else address

    async def send(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        text: str | None = None,
        reply_to: str | None = None,
        tags: dict[str, str] | None = None,
    ) -> SendOutcome:
        """Deliver one message, retrying only what is worth retrying.

        Args:
            to: Recipient address.
            subject: Subject line.
            html: Rendered HTML body.
            text: Plain-text alternative. Supplying one materially improves
                deliverability — a message with no text part looks like bulk
                mail to a spam filter.
            reply_to: Address replies should go to.
            tags: Labels forwarded to Mailjet for its own reporting. Mailjet
                carries one campaign label per message, so several tags are
                joined into one rather than silently losing all but the first.

        Returns:
            The outcome. **Never raises** for a delivery failure: sending is
            always a side effect of something the user already did, and losing
            that because a mail server was briefly unreachable would be the
            wrong trade.
        """
        if not self.is_available:
            return SendOutcome(
                delivered=False,
                error="Email delivery is disabled or no Mailjet credentials are configured.",
                retryable=False,
            )

        message: dict[str, Any] = {
            "From": {
                "Email": self._settings.MAILJET_FROM_EMAIL.strip(),
                "Name": self._settings.MAILJET_FROM_NAME.strip(),
            },
            "To": [{"Email": to}],
            "Subject": subject,
            "HTMLPart": html,
        }
        if text:
            message["TextPart"] = text
        if reply_to:
            message["ReplyTo"] = {"Email": reply_to}
        if tags:
            message["CustomCampaign"] = "|".join(
                f"{name}:{value}" for name, value in sorted(tags.items())
            )[:255]

        payload = {"Messages": [message]}
        last_error = "Delivery did not complete."

        for attempt in range(1, self._settings.EMAIL_MAX_ATTEMPTS + 1):
            outcome = await self._attempt(payload, to=to, subject=subject, attempt=attempt)
            if outcome.delivered or not outcome.retryable:
                return outcome
            last_error = outcome.error or last_error

            if attempt < self._settings.EMAIL_MAX_ATTEMPTS:
                # Exponential backoff. A provider that is rate-limiting or
                # briefly down is not helped by three requests in a row.
                await asyncio.sleep(self._settings.EMAIL_RETRY_BACKOFF_SECONDS * attempt)

        log.warning(
            "Mailjet delivery failed after {} attempt(s) (to={}): {}",
            self._settings.EMAIL_MAX_ATTEMPTS,
            mask_email(to),
            last_error,
        )
        return SendOutcome(
            delivered=False,
            attempts=self._settings.EMAIL_MAX_ATTEMPTS,
            error=last_error,
            retryable=True,
        )

    async def aclose(self) -> None:
        """Close the vendor client's session, if one was ever opened."""
        if self._client is not None:
            client, self._client = self._client, None
            await asyncio.to_thread(client.close)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _attempt(
        self, payload: dict[str, Any], *, to: str, subject: str, attempt: int
    ) -> SendOutcome:
        """Make one call to Mailjet and classify what came back.

        Args:
            payload: The v3.1 request body.
            to: Recipient, for the log.
            subject: Subject line, for the log.
            attempt: Which attempt this is, counting from one.

        Returns:
            The outcome of this single attempt.
        """
        try:
            response = await asyncio.to_thread(self._call, payload)
        except Exception as exc:
            # ``requests`` raises a family of connection and timeout errors,
            # and the SDK adds its own on top. The type is the useful part;
            # the message can carry the URL, which carries nothing secret but
            # is noise here.
            return SendOutcome(
                delivered=False,
                attempts=attempt,
                error=f"The email provider could not be reached: {type(exc).__name__}.",
                retryable=True,
            )

        status_code = int(getattr(response, "status_code", 0))
        body = _body(response)

        if 200 <= status_code < 300:
            message_id, error = _read_message_result(body)
            if message_id is not None or error is None:
                log.info(
                    "Email accepted by Mailjet (to={}, subject={!r}, id={}, attempt={})",
                    mask_email(to),
                    subject,
                    message_id,
                    attempt,
                )
                return SendOutcome(delivered=True, message_id=message_id, attempts=attempt)

            # HTTP said yes, the message did not. Never retried: a rejected
            # address or an unvalidated sender is settled, not transient.
            log.warning(
                "Mailjet rejected a message (to={}, attempt={}): {}",
                mask_email(to),
                attempt,
                error,
            )
            return SendOutcome(
                delivered=False, attempts=attempt, error=self._describe(error), retryable=False
            )

        error = _read_error(body) or f"HTTP {status_code}"
        if status_code in _RETRYABLE_STATUSES:
            return SendOutcome(delivered=False, attempts=attempt, error=error, retryable=True)

        log.warning(
            "Mailjet refused a message permanently (to={}, status={}): {}",
            mask_email(to),
            status_code,
            error,
        )
        return SendOutcome(
            delivered=False, attempts=attempt, error=self._describe(error), retryable=False
        )

    def _call(self, payload: dict[str, Any]) -> Any:
        """Post one payload to Mailjet. Runs on a worker thread."""
        return self._vendor().send.create(data=payload)

    def _vendor(self) -> Any:
        """Return the vendor client, building it on first use."""
        if self._client is None:
            from mailjet_rest import Client

            self._client = Client(
                auth=(
                    (self._settings.MAILJET_API_KEY or "").strip(),
                    (self._settings.MAILJET_SECRET_KEY or "").strip(),
                ),
                version=self._settings.MAILJET_API_VERSION,
                timeout=self._settings.MAILJET_TIMEOUT_SECONDS,
            )
        return self._client

    def _describe(self, error: str | None) -> str:
        """Add the operator-facing hint a bare Mailjet error does not carry.

        Keyed on the error *code* rather than on the wording, which Mailjet is
        free to reword and does not write in English for every account.

        Args:
            error: What Mailjet said, as :func:`_format_errors` rendered it.

        Returns:
            The same message, with the unvalidated-sender case spelt out
            because it is the one every new account hits.
        """
        message = error or "Delivery failed."
        if any(f"[{code}]" in message for code in _SENDER_ERROR_CODES):
            return (
                f"{message} — Mailjet only sends from an address validated in "
                f"the account. Validate {self._settings.MAILJET_FROM_EMAIL} "
                "under Account settings → Sender addresses, or point "
                "MAILJET_FROM_EMAIL at one that already is."
            )
        return message


def _body(response: Any) -> dict[str, Any]:
    """Return a response's decoded body, or an empty mapping."""
    try:
        decoded = response.json()
    except Exception:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _read_message_result(body: dict[str, Any]) -> tuple[str | None, str | None]:
    """Pull the per-message outcome out of a v3.1 success body.

    Args:
        body: Decoded response body.

    Returns:
        A ``(message_id, error)`` pair. Exactly one is usually populated; both
        being ``None`` means the body had a shape this does not recognise,
        which is treated as acceptance because the HTTP layer already said so.
    """
    messages = body.get("Messages")
    if not isinstance(messages, list) or not messages:
        return None, None

    first = messages[0]
    if not isinstance(first, dict):
        return None, None

    if str(first.get("Status", "")).lower() == "error":
        return None, _format_errors(first.get("Errors")) or "Mailjet rejected the message."

    recipients = first.get("To")
    if isinstance(recipients, list) and recipients and isinstance(recipients[0], dict):
        identifier = recipients[0].get("MessageUUID") or recipients[0].get("MessageID")
        if identifier:
            return str(identifier), None

    return None, None


def _read_error(body: dict[str, Any]) -> str | None:
    """Return the message from a failed response, in any shape Mailjet uses."""
    for key in ("ErrorMessage", "ErrorInfo", "Message"):
        value = body.get(key)
        if isinstance(value, str) and value:
            return value

    messages = body.get("Messages")
    if isinstance(messages, list) and messages and isinstance(messages[0], dict):
        return _format_errors(messages[0].get("Errors"))
    return None


def _format_errors(errors: Any) -> str | None:
    """Render Mailjet's per-message error list as one readable line."""
    if not isinstance(errors, list):
        return None

    parts: list[str] = []
    for entry in errors:
        if not isinstance(entry, dict):
            continue
        message = str(entry.get("ErrorMessage") or "").strip()
        code = str(entry.get("ErrorCode") or "").strip()
        if message and code in _SENDER_ERROR_CODES:
            parts.append(f"{message} [{code}]")
        elif message:
            parts.append(message)
    return "; ".join(parts)[:400] or None


__all__ = ["MailjetClient"]
