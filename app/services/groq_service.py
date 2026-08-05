"""Groq chat-completion client.

The only place in the application that talks to the AI provider. It owns the
SDK client, applies the configured model parameters, translates provider
failures into the application's error vocabulary, and records the latency,
model and token usage of every call.

The client is a process-wide singleton: the SDK holds a connection pool, so it
is opened once at startup and closed at shutdown.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Final, Self

from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncGroq,
    AsyncStream,
)
from groq import (
    AuthenticationError as GroqAuthenticationError,
)
from groq import (
    BadRequestError as GroqBadRequestError,
)
from groq import (
    RateLimitError as GroqRateLimitError,
)
from groq.types.chat import ChatCompletion, ChatCompletionChunk

from app.core.config import Settings, settings
from app.core.constants import UpstreamName
from app.core.exceptions import (
    AIProviderError,
    AIRateLimitError,
    AITimeoutError,
    AIUnavailableError,
)
from app.core.logging import get_logger
from app.services.metrics_service import metrics, track_upstream
from app.utils.tokens import TokenUsage, prompt_text

log = get_logger(__name__)

#: Chat message shape accepted by the provider.
type ChatMessage = dict[str, str]

_RETRY_AFTER_HEADER: Final[str] = "retry-after"


@dataclass(frozen=True, slots=True)
class CompletionResult:
    """A finished chat completion.

    Attributes:
        content: The assistant's reply.
        model: Model that produced it.
        usage: Tokens consumed by the exchange.
        finish_reason: Why generation stopped, as reported by the provider.
        latency_ms: Wall-clock duration of the provider call.
    """

    content: str
    model: str
    usage: TokenUsage
    finish_reason: str | None = None
    latency_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class CompletionChunk:
    """One piece of a streamed completion.

    Attributes:
        delta: Text produced since the previous chunk; empty on the final one.
        done: Whether this is the terminal chunk.
        model: Model producing the stream.
        usage: Usage, populated only on the terminal chunk.
        finish_reason: Why generation stopped, on the terminal chunk.
    """

    delta: str = ""
    done: bool = False
    model: str | None = None
    usage: TokenUsage | None = None
    finish_reason: str | None = None


class GroqService:
    """Sends chat completions to Groq and normalises the outcome."""

    _instance: Self | None = None

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        """Return the process-wide service instance."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, config: Settings | None = None) -> None:
        """Initialise the service without opening a connection."""
        if getattr(self, "_initialised", False):
            return
        self.settings: Settings = config or settings
        self._client: AsyncGroq | None = None
        self._initialised = True

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @property
    def is_available(self) -> bool:
        """Whether an API key is configured."""
        return self.settings.ai_enabled

    @property
    def default_model(self) -> str:
        """Model used when a request does not name one."""
        return self.settings.GROQ_MODEL

    def connect(self) -> None:
        """Create the SDK client. Idempotent."""
        if self._client is not None or not self.is_available:
            return
        self._client = AsyncGroq(
            api_key=self.settings.GROQ_API_KEY,
            base_url=self.settings.GROQ_BASE_URL,
            timeout=self.settings.GROQ_TIMEOUT_SECONDS,
            max_retries=self.settings.GROQ_MAX_RETRIES,
        )
        log.info(
            "Groq client created (model={}, timeout={}s)",
            self.settings.GROQ_MODEL,
            self.settings.GROQ_TIMEOUT_SECONDS,
        )

    async def disconnect(self) -> None:
        """Close the SDK client and release its connections."""
        if self._client is None:
            return
        await self._client.close()
        self._client = None
        log.info("Groq client closed")

    @property
    def client(self) -> AsyncGroq:
        """Return the live SDK client.

        Raises:
            AIUnavailableError: If no API key is configured.
        """
        if self._client is None:
            self.connect()
        if self._client is None:
            raise AIUnavailableError()
        return self._client

    # ------------------------------------------------------------------
    # Completions
    # ------------------------------------------------------------------
    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> CompletionResult:
        """Request a complete answer in one response.

        Args:
            messages: The conversation to complete, oldest first.
            model: Model override; defaults to the configured one.
            temperature: Sampling temperature override.
            max_tokens: Completion length override.

        Returns:
            The reply, the model that produced it and the token usage.

        Raises:
            AIUnavailableError: If no API key is configured.
            AITimeoutError: If the provider did not answer in time.
            AIRateLimitError: If the provider's rate limit was hit.
            AIProviderError: If the provider rejected or failed the request.
        """
        chosen_model = model or self.default_model
        started = time.perf_counter()

        try:
            async with track_upstream(UpstreamName.GROQ):
                # The SDK types `create` as returning a completion *or* a
                # stream regardless of the flag, so the concrete branch is
                # asserted here rather than threaded through every use.
                response: ChatCompletion = await self.client.chat.completions.create(  # type: ignore[assignment]
                    model=chosen_model,
                    messages=list(messages),  # type: ignore[arg-type]
                    temperature=self._temperature(temperature),
                    max_tokens=max_tokens or self.settings.GROQ_MAX_TOKENS,
                    top_p=self.settings.GROQ_TOP_P,
                    stream=False,
                )
        except Exception as exc:
            self._raise_for(exc, model=chosen_model, latency_ms=self._elapsed(started))

        latency_ms = self._elapsed(started)
        choice = response.choices[0] if response.choices else None
        content = (choice.message.content if choice and choice.message else "") or ""
        usage = TokenUsage.from_provider(getattr(response, "usage", None))

        log.info(
            "Groq completion ok (model={}, prompt={}, completion={}, total={}, latency={:.0f}ms)",
            response.model or chosen_model,
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.total_tokens,
            latency_ms,
        )
        return CompletionResult(
            content=content,
            model=response.model or chosen_model,
            usage=usage,
            finish_reason=choice.finish_reason if choice else None,
            latency_ms=latency_ms,
        )

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[CompletionChunk]:
        """Stream an answer token by token.

        The final chunk carries ``done=True`` and the usage. When the provider
        reports no usage for a stream, it is estimated from the prompt and the
        text produced, and flagged as an estimate.

        Args:
            messages: The conversation to complete, oldest first.
            model: Model override; defaults to the configured one.
            temperature: Sampling temperature override.
            max_tokens: Completion length override.

        Yields:
            Chunks of the completion, terminated by a ``done`` chunk.

        Raises:
            AIUnavailableError: If no API key is configured.
            AITimeoutError: If the provider did not answer in time.
            AIRateLimitError: If the provider's rate limit was hit.
            AIProviderError: If the provider rejected or failed the request.
        """
        chosen_model = model or self.default_model
        started = time.perf_counter()
        collected: list[str] = []
        usage: TokenUsage | None = None
        finish_reason: str | None = None
        resolved_model = chosen_model

        try:
            async with track_upstream(UpstreamName.GROQ):
                # As above: the SDK's return type is a union whatever the flag
                # says, so the streaming branch is named explicitly here.
                created = await self.client.chat.completions.create(
                    model=chosen_model,
                    messages=list(messages),  # type: ignore[arg-type]
                    temperature=self._temperature(temperature),
                    max_tokens=max_tokens or self.settings.GROQ_MAX_TOKENS,
                    top_p=self.settings.GROQ_TOP_P,
                    stream=True,
                )
                # The SDK types `create` as returning a completion *or* a
                # stream whatever the flag says, so the streaming branch is
                # named explicitly rather than threaded through every use.
                stream: AsyncStream[ChatCompletionChunk] = created  # type: ignore[assignment]
                async for chunk in stream:
                    resolved_model = chunk.model or resolved_model
                    reported = _usage_from_chunk(chunk)
                    if reported is not None:
                        usage = reported

                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finish_reason = choice.finish_reason or finish_reason
                    delta = (choice.delta.content if choice.delta else None) or ""
                    if delta:
                        collected.append(delta)
                        yield CompletionChunk(delta=delta, model=resolved_model)
        except asyncio.CancelledError:
            # The client went away mid-answer. Stop generating — and therefore
            # stop paying for tokens nobody will read — and let the cancellation
            # continue so the request unwinds normally.
            metrics.record_stream(cancelled=True)
            log.info(
                "Groq stream cancelled by the caller after {:.0f}ms ({} chars produced)",
                self._elapsed(started),
                sum(len(part) for part in collected),
            )
            raise
        except Exception as exc:
            self._raise_for(exc, model=chosen_model, latency_ms=self._elapsed(started))

        answer = "".join(collected)
        if usage is None:
            usage = TokenUsage.estimate(prompt_text(messages), answer)

        latency_ms = self._elapsed(started)
        log.info(
            "Groq stream ok (model={}, chars={}, total_tokens={}, estimated={}, latency={:.0f}ms)",
            resolved_model,
            len(answer),
            usage.total_tokens,
            usage.estimated,
            latency_ms,
        )
        yield CompletionChunk(
            done=True, model=resolved_model, usage=usage, finish_reason=finish_reason
        )

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def health(self) -> dict[str, Any]:
        """Return a health report for the AI provider.

        Returns:
            Whether the provider is configured and reachable, plus the model in
            use and the probe latency.
        """
        report: dict[str, Any] = {
            "configured": self.is_available,
            "model": self.default_model,
        }
        if not self.is_available:
            report["healthy"] = False
            return report

        started = time.perf_counter()
        try:
            await self.client.models.list()
            report["healthy"] = True
        except Exception as exc:
            log.warning("Groq health probe failed: {}", type(exc).__name__)
            report["healthy"] = False
            report["error"] = type(exc).__name__
        report["latency_ms"] = self._elapsed(started)
        return report

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _temperature(self, override: float | None) -> float:
        """Return the sampling temperature to use for a request."""
        return self.settings.GROQ_TEMPERATURE if override is None else override

    @staticmethod
    def _elapsed(started: float) -> float:
        """Return milliseconds elapsed since ``started``."""
        return round((time.perf_counter() - started) * 1000, 2)

    def _raise_for(self, exc: Exception, *, model: str, latency_ms: float) -> Any:
        """Translate a provider exception into an application error.

        Args:
            exc: The exception raised by the SDK.
            model: Model the request targeted.
            latency_ms: How long the failed call took.

        Raises:
            AITimeoutError: On a timeout.
            AIRateLimitError: On a rate limit, carrying ``Retry-After``.
            AIProviderError: On any other provider failure.
        """
        if isinstance(exc, APITimeoutError):
            log.warning("Groq timed out after {:.0f}ms (model={})", latency_ms, model)
            raise AITimeoutError() from exc

        if isinstance(exc, GroqRateLimitError):
            retry_after = _retry_after(exc)
            log.warning("Groq rate limited (model={}, retry_after={})", model, retry_after)
            raise AIRateLimitError(
                headers={"Retry-After": retry_after} if retry_after else None
            ) from exc

        if isinstance(exc, GroqAuthenticationError):
            log.error("Groq rejected the API key (model={})", model)
            raise AIProviderError("The AI service credentials were rejected.") from exc

        if isinstance(exc, GroqBadRequestError):
            log.error("Groq rejected the request (model={}): {}", model, exc)
            raise AIProviderError("The AI service rejected this request.") from exc

        if isinstance(exc, APIConnectionError):
            log.error("Could not reach Groq (model={}): {}", model, type(exc).__name__)
            raise AIProviderError("The AI service could not be reached.") from exc

        if isinstance(exc, APIStatusError):
            log.error("Groq returned {} (model={})", exc.status_code, model)
            raise AIProviderError() from exc

        log.opt(exception=exc).error("Unexpected AI provider failure (model={})", model)
        raise AIProviderError() from exc


def _usage_from_chunk(chunk: Any) -> TokenUsage | None:
    """Extract usage from a streamed chunk, if it carries any.

    Groq reports stream usage in an ``x_groq`` envelope on the final chunk, and
    OpenAI-compatible clients may instead populate ``usage`` directly.

    Args:
        chunk: A streamed completion chunk.

    Returns:
        The reported usage, or ``None`` when this chunk carries none.
    """
    direct = getattr(chunk, "usage", None)
    if direct is not None:
        return TokenUsage.from_provider(direct)

    envelope = getattr(chunk, "x_groq", None)
    nested = getattr(envelope, "usage", None) if envelope is not None else None
    return TokenUsage.from_provider(nested) if nested is not None else None


def _retry_after(exc: Exception) -> str | None:
    """Return the ``Retry-After`` header of a rate-limit error, if present."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get(_RETRY_AFTER_HEADER)
    return str(value) if value else None


#: Process-wide Groq service.
groq_service: Final[GroqService] = GroqService()


def get_groq_service() -> GroqService:
    """Return the shared Groq service."""
    return groq_service


async def init_groq() -> None:
    """Open the Groq client during application startup."""
    groq_service.connect()


async def close_groq() -> None:
    """Close the Groq client during application shutdown."""
    await groq_service.disconnect()


__all__ = [
    "ChatMessage",
    "CompletionChunk",
    "CompletionResult",
    "GroqService",
    "close_groq",
    "get_groq_service",
    "groq_service",
    "init_groq",
]
