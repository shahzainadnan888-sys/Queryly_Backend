"""What a mail transport is, and which one this deployment uses.

Two providers are supported — Mailjet and Resend — and they are
interchangeable because they agree on the two things a caller cares about:
:class:`SendOutcome`, and a ``send`` that never raises for a delivery failure.
Everything above this module names neither vendor.

**The provider is chosen by what is configured, not by a mode switch.** A
deployment holding Mailjet credentials sends through Mailjet; one holding a
Resend key sends through Resend. There is deliberately no fallback from one to
the other: a message that quietly went out from whichever sender happened to
be reachable arrives from an address the recipient cannot distinguish from a
spoof, and a provider outage is better reported than papered over.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.core.config import Settings, settings


@dataclass(frozen=True, slots=True)
class SendOutcome:
    """What became of one delivery attempt.

    Attributes:
        delivered: Whether the provider accepted the message. Acceptance, not
            arrival — no provider can promise the second one synchronously.
        message_id: Identifier the provider returned, when it accepted.
        attempts: How many attempts were made.
        error: Why it failed, when it did. Safe to store and to show an
            operator: it never carries a credential.
        retryable: Whether a later attempt could plausibly succeed. ``False``
            for a rejected address or an unverified sender — the caller should
            record the failure rather than schedule a retry.
    """

    delivered: bool
    message_id: str | None = None
    attempts: int = 0
    error: str | None = None
    retryable: bool = False


@runtime_checkable
class EmailTransport(Protocol):
    """Something that can put a message on the wire."""

    @property
    def is_available(self) -> bool:
        """Whether a credential is configured and sending is switched on."""
        ...

    @property
    def sender(self) -> str:
        """The ``From`` header, as ``Name <address>``."""
        ...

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
        """Deliver one message, returning the outcome rather than raising."""
        ...

    async def aclose(self) -> None:
        """Release whatever the transport holds open."""
        ...


#: Process-wide transport, so a connection pool is shared between requests.
_transport: EmailTransport | None = None


def get_email_transport(config: Settings | None = None) -> EmailTransport:
    """Return the shared transport for the configured provider.

    The clients are imported here rather than at module scope because each of
    them imports :class:`SendOutcome` from this module; deferring keeps that
    from being a cycle.

    Args:
        config: Settings instance. Used only when building it the first time.

    Returns:
        The transport.
    """
    global _transport
    if _transport is None:
        active = config or settings
        if active.email_provider == "mailjet":
            from app.services.mailjet_client import MailjetClient

            _transport = MailjetClient(active)
        else:
            from app.services.resend_client import ResendClient

            _transport = ResendClient(active)
    return _transport


async def close_email_transport() -> None:
    """Close the shared transport, if one was built."""
    global _transport
    if _transport is not None:
        await _transport.aclose()
        _transport = None


__all__ = [
    "EmailTransport",
    "SendOutcome",
    "close_email_transport",
    "get_email_transport",
]
