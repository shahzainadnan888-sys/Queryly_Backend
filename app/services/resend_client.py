"""The Resend transport.

Resend's REST API is called directly over ``httpx`` rather than through the
official Python SDK, which is **synchronous**: every send would block the event
loop for the duration of an HTTPS round trip to a third party. In an async
service that is not a small inefficiency, it stalls every other request the
worker is handling.

**A 4xx is never retried.** A rejected address, an unverified sending domain or
a malformed payload will be rejected identically however many times it is
presented, and retrying only delays the failure being recorded. Only timeouts,
connection errors, 429 and 5xx are worth a second attempt.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Final

import httpx

from app.core.config import Settings, settings
from app.core.http import build_client
from app.core.logging import get_logger

log = get_logger(__name__)

#: Statuses worth trying again. Everything else is the caller's problem and
#: will stay the caller's problem.
_RETRYABLE_STATUSES: Final[frozenset[int]] = frozenset({408, 429, 500, 502, 503, 504})

#: Resend's sandbox sender. Sending from it only reaches the account owner's
#: own address; every other recipient is refused with a 403. Recognised here so
#: the failure can be explained rather than merely reported.
_SANDBOX_SENDER: Final[str] = "onboarding@resend.dev"


@dataclass(frozen=True, slots=True)
class SendOutcome:
    """What became of one delivery attempt.

    Attributes:
        delivered: Whether Resend accepted the message.
        message_id: Identifier Resend returned, when it accepted.
        attempts: How many attempts were made.
        error: Why it failed, when it did.
        retryable: Whether a later attempt could plausibly succeed. ``False``
            for a rejected address or an unverified domain — the caller should
            record the failure rather than schedule a retry.
    """

    delivered: bool
    message_id: str | None = None
    attempts: int = 0
    error: str | None = None
    retryable: bool = False


class ResendClient:
    """Sends messages through Resend."""

    def __init__(self, config: Settings | None = None) -> None:
        """Prepare the client.

        The HTTP client is built lazily: a worker that never sends an email
        should not hold a connection pool open for one.

        Args:
            config: Settings instance. Defaults to the global singleton.
        """
        self._settings = config or settings
        self._client: httpx.AsyncClient | None = None

    @property
    def is_available(self) -> bool:
        """Whether a credential is configured and sending is switched on."""
        return bool(
            self._settings.EMAIL_ENABLED
            and self._settings.RESEND_API_KEY
            and self._settings.RESEND_API_KEY.strip()
        )

    @property
    def is_sandbox(self) -> bool:
        """Whether the configured sender is Resend's shared sandbox address.

        A deployment in this state can only deliver to the Resend account
        owner. Worth surfacing in a health report: everything will look
        correct until a real user tries to sign up.
        """
        return self._settings.RESEND_FROM_EMAIL.strip().lower() == _SANDBOX_SENDER

    @property
    def sender(self) -> str:
        """Return the ``From`` header, as ``Name <address>``."""
        name = self._settings.RESEND_FROM_NAME.strip()
        address = self._settings.RESEND_FROM_EMAIL.strip()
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
            reply_to: Address replies should go to, overriding the default.
            tags: Labels forwarded to Resend for its own analytics.

        Returns:
            The outcome. **Never raises** for a delivery failure: sending is
            always a side effect of something the user already did, and losing
            that action because a mail server was briefly unreachable would be
            the wrong trade.
        """
        if not self.is_available:
            return SendOutcome(
                delivered=False,
                error="Email delivery is disabled or no Resend API key is configured.",
                retryable=False,
            )

        payload: dict[str, Any] = {
            "from": self.sender,
            "to": [to],
            "subject": subject,
            "html": html,
        }
        if text:
            payload["text"] = text
        if reply_to or self._settings.RESEND_REPLY_TO:
            payload["reply_to"] = reply_to or self._settings.RESEND_REPLY_TO
        if tags:
            # Resend accepts tags as name/value pairs and rejects values
            # outside [A-Za-z0-9_-], so they are sanitised rather than sent
            # raw and having the whole message refused over a label.
            payload["tags"] = [
                {"name": _slug(name), "value": _slug(value)} for name, value in tags.items()
            ]

        last_error = "Delivery did not complete."
        retryable = True

        for attempt in range(1, self._settings.EMAIL_MAX_ATTEMPTS + 1):
            try:
                response = await self._http().post(
                    "/emails",
                    json=payload,
                    headers={"Authorization": f"Bearer {self._settings.RESEND_API_KEY}"},
                )
            except httpx.TimeoutException:
                last_error = "The email provider did not respond in time."
            except httpx.HTTPError as exc:
                last_error = f"The email provider could not be reached: {type(exc).__name__}."
            else:
                if response.is_success:
                    message_id = _message_id(response)
                    log.info(
                        "Email accepted by Resend (to={}, subject={!r}, id={}, attempt={})",
                        _mask(to),
                        subject,
                        message_id,
                        attempt,
                    )
                    return SendOutcome(
                        delivered=True, message_id=message_id, attempts=attempt
                    )

                last_error = self._describe(response)
                if response.status_code not in _RETRYABLE_STATUSES:
                    # Permanent. Stop immediately rather than spending the
                    # remaining attempts learning the same thing twice more.
                    log.warning(
                        "Resend rejected a message permanently (to={}, status={}): {}",
                        _mask(to),
                        response.status_code,
                        last_error,
                    )
                    return SendOutcome(
                        delivered=False,
                        attempts=attempt,
                        error=last_error,
                        retryable=False,
                    )

            if attempt < self._settings.EMAIL_MAX_ATTEMPTS:
                # Exponential backoff. A provider that is rate-limiting or
                # briefly down is not helped by three requests in a row.
                await asyncio.sleep(self._settings.EMAIL_RETRY_BACKOFF_SECONDS * attempt)

        log.warning(
            "Resend delivery failed after {} attempt(s) (to={}): {}",
            self._settings.EMAIL_MAX_ATTEMPTS,
            _mask(to),
            last_error,
        )
        return SendOutcome(
            delivered=False,
            attempts=self._settings.EMAIL_MAX_ATTEMPTS,
            error=last_error,
            retryable=retryable,
        )

    async def aclose(self) -> None:
        """Close the HTTP client, if one was ever opened."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _http(self) -> httpx.AsyncClient:
        """Return the client, building it on first use."""
        if self._client is None:
            self._client = build_client(
                base_url=self._settings.RESEND_BASE_URL,
                timeout_seconds=self._settings.RESEND_TIMEOUT_SECONDS,
                headers={"Content-Type": "application/json"},
                config=self._settings,
            )
        return self._client

    def _describe(self, response: httpx.Response) -> str:
        """Turn a Resend error response into something an operator can act on.

        Args:
            response: The failed response.

        Returns:
            A readable explanation, with the sandbox case spelt out because it
            is the one every new deployment hits.
        """
        try:
            body = response.json()
            message = str(body.get("message") or body.get("name") or response.text)
        except ValueError:
            message = response.text[:200] or f"HTTP {response.status_code}"

        if response.status_code == 403 and self.is_sandbox:
            return (
                f"{message} — this deployment is still sending from Resend's "
                f"sandbox address ({_SANDBOX_SENDER}), which only delivers to "
                "the Resend account owner. Verify a domain and set "
                "RESEND_FROM_EMAIL to an address on it."
            )
        return message


def _message_id(response: httpx.Response) -> str | None:
    """Return the identifier Resend assigned, when it gave one."""
    try:
        body = response.json()
    except ValueError:
        return None
    identifier = body.get("id")
    return str(identifier) if identifier else None


def _slug(value: str) -> str:
    """Reduce a tag to the characters Resend accepts."""
    return "".join(char if char.isalnum() or char in "_-" else "_" for char in value)[:64]


def _mask(address: str) -> str:
    """Partially mask an address so the logs do not become a mailing list.

    Args:
        address: The recipient address.

    Returns:
        The address with most of the local part hidden, e.g. ``mu***@gmail.com``.
    """
    local, _, domain = address.partition("@")
    if not domain:
        return "***"
    visible = local[:2]
    return f"{visible}***@{domain}"


#: Process-wide client, so the connection pool is shared between requests.
_client: ResendClient | None = None


def get_resend_client(config: Settings | None = None) -> ResendClient:
    """Return the shared Resend client.

    Args:
        config: Settings instance. Used only when building it the first time.

    Returns:
        The client.
    """
    global _client
    if _client is None:
        _client = ResendClient(config)
    return _client


async def close_resend_client() -> None:
    """Close the shared client, if one was built."""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


__all__ = [
    "ResendClient",
    "SendOutcome",
    "close_resend_client",
    "get_resend_client",
]
