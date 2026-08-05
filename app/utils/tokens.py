"""Token accounting helpers.

The provider reports exact usage on every completed request, and that number is
always preferred. These helpers only cover the gaps: budgeting a prompt before
it is sent, and attributing a token count to each stored message when a stream
ends without a usage report.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.constants import CHARS_PER_TOKEN, TOKENS_PER_MESSAGE_OVERHEAD


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Tokens consumed by one exchange with the model.

    Attributes:
        prompt_tokens: Tokens consumed by the prompt.
        completion_tokens: Tokens produced by the model.
        total_tokens: Sum of both, as reported by the provider.
        estimated: Whether the numbers were estimated rather than reported.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated: bool = False

    @classmethod
    def from_provider(cls, usage: Any) -> TokenUsage:
        """Build usage from a provider payload.

        Args:
            usage: The provider's usage object or mapping, which may be
                ``None`` when the response carried no accounting.

        Returns:
            The reported usage, or an empty estimate when nothing was reported.
        """
        if usage is None:
            return cls(estimated=True)

        prompt = _read_int(usage, "prompt_tokens")
        completion = _read_int(usage, "completion_tokens")
        total = _read_int(usage, "total_tokens") or prompt + completion
        return cls(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
            estimated=False,
        )

    @classmethod
    def estimate(cls, prompt: str, completion: str) -> TokenUsage:
        """Approximate usage from the text of an exchange.

        Args:
            prompt: The full prompt text sent to the model.
            completion: The text the model produced.

        Returns:
            An estimated usage, flagged as such.
        """
        prompt_tokens = estimate_tokens(prompt)
        completion_tokens = estimate_tokens(completion)
        return cls(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            estimated=True,
        )

    def as_dict(self) -> dict[str, Any]:
        """Return the usage as a JSON-serialisable mapping."""
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "estimated": self.estimated,
        }


def estimate_tokens(text: str) -> int:
    """Approximate how many tokens a piece of text occupies.

    Uses the conventional four-characters-per-token heuristic. It is only ever
    a fallback: exact counts come from the provider.

    Args:
        text: Text to measure.

    Returns:
        The estimated token count, at least ``1`` for non-empty text.
    """
    if not text:
        return 0
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN))


def estimate_messages_tokens(messages: Sequence[dict[str, Any]]) -> int:
    """Approximate the token cost of a chat prompt.

    Args:
        messages: Chat messages in the provider's ``{"role", "content"}`` shape.

    Returns:
        The estimated total, including per-message role overhead.
    """
    return sum(
        estimate_tokens(str(message.get("content", ""))) + TOKENS_PER_MESSAGE_OVERHEAD
        for message in messages
    )


def prompt_text(messages: Iterable[dict[str, Any]]) -> str:
    """Flatten chat messages into the text used for estimation.

    Args:
        messages: Chat messages in the provider's shape.

    Returns:
        The concatenated message contents.
    """
    return "\n".join(str(message.get("content", "")) for message in messages)


def _read_int(source: Any, field: str) -> int:
    """Read a non-negative integer from an object or mapping.

    Args:
        source: Provider usage object or mapping.
        field: Field to read.

    Returns:
        The value, or ``0`` when it is missing or unusable.
    """
    value = source.get(field) if isinstance(source, dict) else getattr(source, field, None)
    if value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


__all__ = [
    "TokenUsage",
    "estimate_messages_tokens",
    "estimate_tokens",
    "prompt_text",
]
