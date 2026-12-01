"""Usage events and their cost estimates (TASK-10.06).

``PriceTable`` turns token counts into an estimated cost in USD with ``Decimal`` arithmetic,
never floats: ``tokens x price per million / 1,000,000``, rounded half-up to the micro-dollar
(``usage_events.cost_usd`` is ``numeric(12, 6)``).

* A model's price is found by its exact name, else by the longest configured name it starts
  with followed by ``-`` (a provider reports ``gpt-4o-mini-2024-07-18`` for ``gpt-4o-mini``).
* Local providers (``fastembed``, the ``fake`` LLM) cost 0 without looking anything up.
* A paid model with no price is recorded at 0 and logged once per model
  (``usage.price_unknown``): the event and its tokens are kept, the cost is visibly unknown
  in the logs rather than invented.

``usage_event`` builds the row for any AI call; ``completion_event`` builds it from a model
answer or a rewrite (``LLM_COMPLETION``, ``QUERY_REWRITE``). When a service does not report
token usage, the event records 0 tokens and 0 cost and logs ``usage.tokens_unknown``.
"""

import uuid
from decimal import ROUND_HALF_UP, Decimal

from app.config.settings import ModelPrice, PricingSettings
from app.core.logging import get_logger
from app.models.usage_event import COST_PRECISION, COST_SCALE, UsageEvent, UsageEventType
from app.rag.llm import Usage

logger = get_logger("cortex.usage")

FREE_PROVIDERS = frozenset({"fastembed", "fake"})
MILLION = Decimal(1_000_000)
MICRO_DOLLAR = Decimal(1).scaleb(-COST_SCALE)  # 0.000001
MAX_COST = Decimal(10) ** (COST_PRECISION - COST_SCALE) - MICRO_DOLLAR  # 999999.999999


class PriceTable:
    def __init__(self, prices: dict[str, ModelPrice] | None = None) -> None:
        self._prices = dict(prices or {})
        self._warned: set[str] = set()

    @classmethod
    def from_settings(cls, pricing: PricingSettings) -> "PriceTable":
        return cls(pricing.models)

    def price(self, model: str) -> ModelPrice | None:
        if model in self._prices:
            return self._prices[model]
        matches = [name for name in self._prices if model.startswith(name + "-")]
        return self._prices[max(matches, key=len)] if matches else None

    def cost(self, provider: str, model: str, input_tokens: int, output_tokens: int) -> Decimal:
        """Estimated USD for one call, exact to the micro-dollar."""
        if input_tokens < 0 or output_tokens < 0:
            raise ValueError("Token counts cannot be negative.")
        if provider in FREE_PROVIDERS:
            return Decimal(0).quantize(MICRO_DOLLAR)
        price = self.price(model)
        if price is None:
            if model not in self._warned:
                self._warned.add(model)
                logger.warning("usage.price_unknown", provider=provider, model=model)
            return Decimal(0).quantize(MICRO_DOLLAR)
        raw = (
            input_tokens * price.input_per_million_usd
            + output_tokens * price.output_per_million_usd
        ) / MILLION
        cost = raw.quantize(MICRO_DOLLAR, rounding=ROUND_HALF_UP)
        if cost > MAX_COST:
            raise ValueError(f"A cost of {cost} USD does not fit usage_events.cost_usd.")
        return cost


def usage_event(
    prices: PriceTable,
    *,
    event_type: UsageEventType,
    organization_id: uuid.UUID,
    user_id: uuid.UUID | None,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int = 0,
    latency_ms: float | None = None,
    message_id: uuid.UUID | None = None,
    document_id: uuid.UUID | None = None,
) -> UsageEvent:
    return UsageEvent(
        organization_id=organization_id,
        user_id=user_id,
        event_type=event_type,
        provider=provider,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=prices.cost(provider, model, input_tokens, output_tokens),
        latency_ms=None if latency_ms is None else max(0, round(latency_ms)),
        message_id=message_id,
        document_id=document_id,
    )


def completion_event(
    prices: PriceTable,
    *,
    event_type: UsageEventType,
    organization_id: uuid.UUID,
    user_id: uuid.UUID | None,
    provider: str,
    model: str,
    usage: Usage | None,
    latency_ms: float,
    message_id: uuid.UUID | None = None,
) -> UsageEvent:
    """The event for a model call (an answer or a rewrite)."""
    if event_type not in (UsageEventType.LLM_COMPLETION, UsageEventType.QUERY_REWRITE):
        raise ValueError(f"{event_type} is not a language model call.")
    if usage is None:
        logger.warning("usage.tokens_unknown", provider=provider, model=model)
    return usage_event(
        prices,
        event_type=event_type,
        organization_id=organization_id,
        user_id=user_id,
        provider=provider,
        model=model,
        input_tokens=usage.prompt_tokens if usage else 0,
        output_tokens=usage.completion_tokens if usage else 0,
        latency_ms=latency_ms,
        message_id=message_id,
    )
