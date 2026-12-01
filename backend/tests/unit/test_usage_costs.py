"""Cost estimates and usage events (TASK-10.06): Decimal math, the price table, the event
builders and the pricing settings."""

import uuid
from decimal import Decimal

import pytest
import structlog

from app.config import Settings
from app.config.settings import ModelPrice, PricingSettings
from app.models.usage_event import UsageEventType
from app.rag.llm import Usage
from app.services.usage import (
    MAX_COST,
    PriceTable,
    completion_event,
    usage_event,
)

ORG, USER, MESSAGE, DOCUMENT = (uuid.UUID(int=i) for i in range(1, 5))


def price(inp: str, out: str = "0") -> ModelPrice:
    return ModelPrice(input_per_million_usd=Decimal(inp), output_per_million_usd=Decimal(out))


TABLE = PriceTable(
    {
        "gpt-4o-mini": price("0.15", "0.60"),
        "gpt-4o": price("2.50", "10.00"),
        "text-embedding-3-small": price("0.02"),
        "tenth": price("0.1"),
    }
)


# --- the math -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "inp", "out", "expected"),
    [
        ("gpt-4o-mini", 1_000_000, 0, "0.150000"),
        ("gpt-4o-mini", 0, 1_000_000, "0.600000"),
        # (1234 x 0.15 + 567 x 0.60) / 1e6 = 0.0005253 -> 0.000525
        ("gpt-4o-mini", 1234, 567, "0.000525"),
        ("gpt-4o", 3000, 500, "0.012500"),
        ("text-embedding-3-small", 12_345, 0, "0.000247"),  # 0.0002469 rounds up
        ("gpt-4o-mini", 0, 0, "0.000000"),
    ],
)
def test_costs_are_exact_to_the_micro_dollar(model: str, inp: int, out: int, expected: str) -> None:
    cost = TABLE.cost("openai_compatible", model, inp, out)
    assert cost == Decimal(expected)
    assert isinstance(cost, Decimal)
    assert cost.as_tuple().exponent == -6  # always six decimals, like the column


def test_half_a_micro_dollar_rounds_up() -> None:
    # 5 tokens x 0.1 / 1e6 = 0.0000005: half up -> 0.000001 (half even would give 0)
    assert TABLE.cost("openai_compatible", "tenth", 5, 0) == Decimal("0.000001")
    assert TABLE.cost("openai_compatible", "tenth", 4, 0) == Decimal("0.000000")


def test_a_million_small_costs_add_up_exactly() -> None:
    one = TABLE.cost("openai_compatible", "gpt-4o-mini", 1000, 100)  # 0.000210
    assert one == Decimal("0.000210")
    assert sum([one] * 1_000_000, Decimal(0)) == Decimal("210.000000")


def test_negative_tokens_and_impossible_costs_are_refused() -> None:
    with pytest.raises(ValueError, match="negative"):
        TABLE.cost("openai_compatible", "gpt-4o", -1, 0)
    with pytest.raises(ValueError, match="negative"):
        TABLE.cost("openai_compatible", "gpt-4o", 0, -1)
    with pytest.raises(ValueError, match="does not fit"):
        TABLE.cost("openai_compatible", "gpt-4o", 400_000_000_000, 0)  # 1,000,000 USD


def test_the_largest_storable_cost_is_accepted() -> None:
    exact = PriceTable({"m": price("1")})
    tokens = int(MAX_COST * 1_000_000)  # 999999.999999 USD at 1 USD per million
    assert exact.cost("openai_compatible", "m", tokens, 0) == MAX_COST


# --- the price table ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reported", "entry"),
    [
        ("gpt-4o-mini", "gpt-4o-mini"),
        ("gpt-4o-mini-2024-07-18", "gpt-4o-mini"),  # a dated version
        ("gpt-4o-2024-08-06", "gpt-4o"),
        ("gpt-4o", "gpt-4o"),
    ],
)
def test_a_reported_model_finds_its_entry(reported: str, entry: str) -> None:
    assert TABLE.price(reported) == TABLE.price(entry)
    assert TABLE.price(reported) is not None


def test_the_longest_matching_entry_wins_whatever_the_order() -> None:
    reversed_table = PriceTable({"gpt-4o-mini": price("0.15"), "gpt-4o": price("2.50")})
    in_order = PriceTable({"gpt-4o": price("2.50"), "gpt-4o-mini": price("0.15")})
    for table in (reversed_table, in_order):
        found = table.price("gpt-4o-mini-2024-07-18")
        assert found is not None
        assert found.input_per_million_usd == Decimal("0.15")


@pytest.mark.parametrize("reported", ["gpt-4omini", "gpt", "mini", "GPT-4O-MINI", "x-gpt-4o"])
def test_other_names_do_not_match(reported: str) -> None:
    assert TABLE.price(reported) is None


@pytest.mark.parametrize("provider", ["fastembed", "fake"])
def test_local_providers_are_free_without_a_lookup(provider: str) -> None:
    with structlog.testing.capture_logs() as logs:
        free = TABLE.cost(provider, "gpt-4o", 10**9, 10**9)
        assert free == Decimal("0.000000")
        assert free.as_tuple().exponent == -6  # stored and shown like every other cost
        assert TABLE.cost(provider, "BAAI/bge-small-en-v1.5", 500, 0) == Decimal("0")
    assert logs == []


def test_an_unknown_paid_model_costs_zero_and_is_reported_once() -> None:
    table = PriceTable({})
    with structlog.testing.capture_logs() as logs:
        first = table.cost("openai_compatible", "mystery-model", 1000, 100)
        table.cost("openai_compatible", "mystery-model", 5, 5)
        table.cost("openai_compatible", "other-model", 5, 5)
    assert first == Decimal("0.000000")
    warnings = [e for e in logs if e["event"] == "usage.price_unknown"]
    assert [w["model"] for w in warnings] == ["mystery-model", "other-model"]


def test_embedding_models_need_no_output_price() -> None:
    assert ModelPrice(input_per_million_usd=Decimal("0.02")).output_per_million_usd == 0


# --- events ---------------------------------------------------------------------------------


def test_a_usage_event_carries_the_call_and_its_cost() -> None:
    event = usage_event(
        TABLE,
        event_type=UsageEventType.QUERY_EMBEDDING,
        organization_id=ORG,
        user_id=USER,
        provider="openai_compatible",
        model="text-embedding-3-small",
        input_tokens=50_000,
        latency_ms=12.6,
        message_id=MESSAGE,
    )
    assert (event.organization_id, event.user_id, event.message_id, event.document_id) == (
        ORG,
        USER,
        MESSAGE,
        None,
    )
    assert (event.event_type, event.provider, event.model) == (
        UsageEventType.QUERY_EMBEDDING,
        "openai_compatible",
        "text-embedding-3-small",
    )
    assert (event.input_tokens, event.output_tokens, event.latency_ms) == (50_000, 0, 13)
    assert event.cost_usd == Decimal("0.001000")


@pytest.mark.parametrize(("latency", "stored"), [(None, None), (0.4, 0), (-3.0, 0), (99.5, 100)])
def test_latency_is_stored_in_whole_non_negative_milliseconds(
    latency: float | None, stored: int | None
) -> None:
    event = usage_event(
        TABLE,
        event_type=UsageEventType.DOC_EMBEDDING,
        organization_id=ORG,
        user_id=None,
        provider="fastembed",
        model="BAAI/bge-small-en-v1.5",
        input_tokens=10,
        latency_ms=latency,
        document_id=DOCUMENT,
    )
    assert event.latency_ms == stored
    assert event.document_id == DOCUMENT


@pytest.mark.parametrize("kind", [UsageEventType.LLM_COMPLETION, UsageEventType.QUERY_REWRITE])
def test_a_model_call_becomes_an_event_with_its_token_usage(kind: UsageEventType) -> None:
    event = completion_event(
        TABLE,
        event_type=kind,
        organization_id=ORG,
        user_id=USER,
        provider="openai_compatible",
        model="gpt-4o-mini-2024-07-18",
        usage=Usage(prompt_tokens=1234, completion_tokens=567),
        latency_ms=812.5,
        message_id=MESSAGE,
    )
    assert (event.event_type, event.input_tokens, event.output_tokens) == (kind, 1234, 567)
    assert event.cost_usd == Decimal("0.000525")
    assert (event.latency_ms, event.message_id) == (812, MESSAGE)


def test_a_call_without_reported_usage_is_recorded_at_zero_with_a_warning() -> None:
    with structlog.testing.capture_logs() as logs:
        event = completion_event(
            TABLE,
            event_type=UsageEventType.LLM_COMPLETION,
            organization_id=ORG,
            user_id=USER,
            provider="openai_compatible",
            model="gpt-4o",
            usage=None,
            latency_ms=100,
        )
    assert (event.input_tokens, event.output_tokens, event.cost_usd) == (0, 0, Decimal(0))
    assert [e["event"] for e in logs] == ["usage.tokens_unknown"]


@pytest.mark.parametrize(
    "kind", [UsageEventType.DOC_EMBEDDING, UsageEventType.QUERY_EMBEDDING, UsageEventType.RERANK]
)
def test_only_model_calls_are_completion_events(kind: UsageEventType) -> None:
    with pytest.raises(ValueError, match="not a language model call"):
        completion_event(
            TABLE,
            event_type=kind,
            organization_id=ORG,
            user_id=None,
            provider="fake",
            model="fake-llm",
            usage=None,
            latency_ms=0,
        )


# --- settings -------------------------------------------------------------------------------


def test_prices_come_from_the_environment_as_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CORTEX_PRICING__MODELS",
        '{"gpt-4o-mini": {"input_per_million_usd": "0.15", "output_per_million_usd": 0.6},'
        ' "text-embedding-3-small": {"input_per_million_usd": "0.02"}}',
    )
    settings = Settings(_env_file=None)
    table = PriceTable.from_settings(settings.pricing)

    mini = table.price("gpt-4o-mini")
    assert mini is not None
    assert (mini.input_per_million_usd, mini.output_per_million_usd) == (
        Decimal("0.15"),
        Decimal("0.6"),
    )
    assert table.cost("openai_compatible", "gpt-4o-mini", 1234, 567) == Decimal("0.000525")


def test_prices_default_to_an_empty_table() -> None:
    assert Settings(_env_file=None).pricing.models == {}


def test_negative_prices_are_refused() -> None:
    with pytest.raises(ValueError, match="greater than or equal to 0"):
        PricingSettings(models={"m": {"input_per_million_usd": "-1"}})  # type: ignore[dict-item]
