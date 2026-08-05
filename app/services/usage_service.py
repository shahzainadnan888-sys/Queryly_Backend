"""Model-usage accounting.

:class:`~app.models.conversation.Conversation` carries running totals, which is
what the sidebar and the dashboard read. This service writes the ledger behind
them — one immutable row per completion — so usage can be attributed after the
fact: per model, per day, per account. A running total cannot answer "what did
last Tuesday cost", and reconstructing it from messages guesses at the model.

**Cost is an estimate and is labelled as one.** Rates are configured per
million tokens and change without notice, and a provider's own invoice is the
only authority. The figure here is for showing a user roughly what they are
using, not for billing them.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final

from app.core.config import Settings
from app.core.constants import COST_SCALE
from app.models.ai_usage import AIUsage
from app.repositories.platform_repository import AIUsageRepository
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService
from app.utils.tokens import TokenUsage

#: Tokens a rate is quoted per.
_RATE_UNIT: Final[Decimal] = Decimal(1_000_000)

#: USD per million tokens, by model. Groq's published rates at the time of
#: writing. A model absent from this table falls back to :data:`_DEFAULT_RATE`
#: rather than being recorded as free — an unpriced model is an unknown cost,
#: not a zero one, and reporting zero would quietly understate every total.
_RATES: Final[dict[str, tuple[Decimal, Decimal]]] = {
    "llama-3.3-70b-versatile": (Decimal("0.59"), Decimal("0.79")),
    "llama-3.1-8b-instant": (Decimal("0.05"), Decimal("0.08")),
    "llama-3.1-70b-versatile": (Decimal("0.59"), Decimal("0.79")),
    "openai/gpt-oss-120b": (Decimal("0.15"), Decimal("0.75")),
    "openai/gpt-oss-20b": (Decimal("0.10"), Decimal("0.50")),
    "moonshotai/kimi-k2-instruct": (Decimal("1.00"), Decimal("3.00")),
    "qwen/qwen3-32b": (Decimal("0.29"), Decimal("0.59")),
    "gemma2-9b-it": (Decimal("0.20"), Decimal("0.20")),
}

#: Rate assumed for a model with no published price, in USD per million tokens.
_DEFAULT_RATE: Final[tuple[Decimal, Decimal]] = (Decimal("0.59"), Decimal("0.79"))


class UsageService(BaseService):
    """Records and reports what the AI provider was asked to do."""

    def __init__(
        self,
        usage: AIUsageRepository,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the ledger repository.

        Args:
            usage: Repository over the usage ledger.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=usage.session, config=config)
        self.usage = usage

    async def record(
        self,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        model: str,
        usage: TokenUsage,
        latency_ms: float | None = None,
    ) -> AIUsage:
        """Write one completion to the ledger.

        Args:
            user_id: Account the completion is billed to.
            conversation_id: Thread it belonged to, when it belonged to one.
            model: Model that served it.
            usage: Tokens consumed, as reported or estimated.
            latency_ms: How long the provider took.

        Returns:
            The persisted ledger row.
        """
        prompt_tokens = max(0, usage.prompt_tokens)
        completion_tokens = max(0, usage.completion_tokens)

        return await self.usage.create(
            user_id=user_id,
            conversation_id=conversation_id,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            estimated_cost=self.estimate_cost(
                model, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
            ),
            latency_ms=int(latency_ms) if latency_ms is not None else None,
        )

    @staticmethod
    def estimate_cost(model: str, *, prompt_tokens: int, completion_tokens: int) -> Decimal:
        """Return the estimated USD cost of one completion.

        Computed in :class:`~decimal.Decimal` throughout. Costs are summed over
        millions of rows, and binary floating point accumulates a drift that
        would eventually be visible in a total shown to a user.

        Args:
            model: Model that served the completion.
            prompt_tokens: Tokens consumed by the prompt.
            completion_tokens: Tokens produced by the model.

        Returns:
            The estimate, quantised to the ledger's scale.
        """
        prompt_rate, completion_rate = _RATES.get(model, _DEFAULT_RATE)
        cost = (
            Decimal(prompt_tokens) * prompt_rate + Decimal(completion_tokens) * completion_rate
        ) / _RATE_UNIT
        return cost.quantize(Decimal(1).scaleb(-COST_SCALE), rounding=ROUND_HALF_UP)

    async def summary(self, user_id: uuid.UUID, *, since: datetime | None = None) -> dict[str, Any]:
        """Return what an account has consumed.

        Args:
            user_id: Account to summarise.
            since: Only count completions at or after this instant.

        Returns:
            Token totals, the request count, the estimated cost and a
            per-model breakdown.
        """
        totals = await self.usage.totals_for_user(user_id, since=since)
        return {**totals, "by_model": await self.usage.usage_by_model(user_id)}

    async def history(self, user_id: uuid.UUID, params: PaginationParams) -> Page[AIUsage]:
        """Return a page of an account's ledger, newest first.

        Args:
            user_id: Account whose ledger is listed.
            params: Validated pagination parameters.

        Returns:
            A page of ledger entries.
        """
        return await self.usage.paginate_for_user(user_id, params)


__all__ = ["UsageService"]
