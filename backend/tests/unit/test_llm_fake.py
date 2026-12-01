"""The scripted fake LLM and the provider factory (TASK-10.01)."""

from collections.abc import Sequence

import pytest

from app.config.settings import LLMSettings
from app.rag.llm import (
    ChatMessage,
    Completion,
    Delta,
    FakeLLM,
    LLMProvider,
    LLMRequestError,
    LLMUnavailableError,
    OpenAICompatibleLLM,
    Usage,
    create_llm,
)
from app.rag.llm.fake import DEFAULT_ANSWER, FakeCall

pytestmark = pytest.mark.anyio

QUESTION = [ChatMessage("system", "Be brief."), ChatMessage("user", "When is payday?")]


def last_user_message(messages: Sequence[ChatMessage]) -> str:
    return f"You asked: {messages[-1].content}"


async def test_the_script_is_followed_in_order_then_the_default_answers() -> None:
    fake = FakeLLM(["First.", last_user_message, LLMUnavailableError("down")])

    first = await fake.complete(QUESTION)
    second = await fake.complete(QUESTION, max_tokens=10, temperature=0.0)
    with pytest.raises(LLMUnavailableError):
        await fake.complete(QUESTION)
    fourth = await fake.complete(QUESTION)

    assert [first.text, second.text, fourth.text] == [
        "First.",
        "You asked: When is payday?",
        DEFAULT_ANSWER,
    ]
    assert fake.calls[1] == FakeCall(tuple(QUESTION), 10, 0.0, streamed=False)
    assert len(fake.calls) == 4  # the failed call is recorded too


async def test_answers_can_be_queued_later_with_a_custom_default() -> None:
    fake = FakeLLM(default="Not found.")
    fake.queue("Queued.")
    assert (await fake.complete(QUESTION)).text == "Queued."
    assert (await fake.complete(QUESTION)).text == "Not found."


async def test_usage_counts_words_and_the_completion_names_the_model() -> None:
    completion = await FakeLLM(["Payday is Friday."], model="fake-x").complete(QUESTION)
    assert completion == Completion(
        text="Payday is Friday.",
        model="fake-x",
        usage=Usage(prompt_tokens=5, completion_tokens=3),
        finish_reason="stop",
        latency_ms=0.0,
    )


async def test_a_cut_answer_can_be_scripted() -> None:
    completion = await FakeLLM(["Cut"], finish_reason="length").complete(QUESTION)
    assert completion.truncated


@pytest.mark.parametrize("reason", ["stop", "content_filter", "tool_calls"])
async def test_only_the_length_limit_counts_as_truncated(reason: str) -> None:
    assert not (await FakeLLM(finish_reason=reason).complete(QUESTION)).truncated


async def test_max_tokens_below_one_is_refused() -> None:
    with pytest.raises(LLMRequestError, match="max_tokens"):
        await FakeLLM().complete(QUESTION, max_tokens=0)


async def test_the_stream_hands_out_words_then_the_whole_answer() -> None:
    fake = FakeLLM(["Payday is Friday."])

    items = [item async for item in fake.stream(QUESTION, max_tokens=7)]

    assert items[:-1] == [Delta("Payday"), Delta(" is"), Delta(" Friday.")]
    final = items[-1]
    assert isinstance(final, Completion)
    assert final.text == "".join(i.text for i in items[:-1] if isinstance(i, Delta))
    assert fake.calls == [FakeCall(tuple(QUESTION), 7, None, streamed=True)]


async def test_a_scripted_failure_also_breaks_a_stream() -> None:
    fake = FakeLLM([LLMUnavailableError("down")])
    with pytest.raises(LLMUnavailableError):
        [item async for item in fake.stream(QUESTION)]


async def test_no_messages_is_refused() -> None:
    with pytest.raises(LLMRequestError):
        await FakeLLM().complete([])


async def test_closing_is_recorded() -> None:
    fake = FakeLLM()
    await fake.aclose()
    assert fake.closed


def test_the_fake_meets_the_contract() -> None:
    assert isinstance(FakeLLM(), LLMProvider)


# --- the factory ----------------------------------------------------------------------------


def test_the_factory_builds_the_fake_with_the_configured_model() -> None:
    built = create_llm(LLMSettings(provider="fake", model="fake-y"))
    assert isinstance(built, FakeLLM)
    assert built.model == "fake-y"


async def test_the_factory_builds_the_http_provider_from_the_settings() -> None:
    settings = LLMSettings(
        base_url="https://llm.example/v1",
        api_key="sk-factory-test-key-789",  # type: ignore[arg-type]
        model="gpt-z",
        timeout_seconds=30,
        max_output_tokens=512,
        temperature=0.5,
        max_retries=4,
        retry_max_wait_seconds=7,
        stream_include_usage=False,
    )
    built = create_llm(settings)
    assert isinstance(built, OpenAICompatibleLLM)
    try:
        assert built.model == "gpt-z"
        assert str(built._client.base_url) == "https://llm.example/v1/"
        assert built._client.headers["Authorization"] == "Bearer sk-factory-test-key-789"
        assert built._client.timeout.read == 30
        assert (built._max_output_tokens, built._temperature) == (512, 0.5)
        assert (built._max_retries, built._max_wait, built._stream_include_usage) == (4, 7, False)
    finally:
        await built.aclose()


def test_llm_defaults() -> None:
    llm = LLMSettings()
    assert (llm.provider, llm.max_retries, llm.retry_max_wait_seconds) == (
        "openai_compatible",
        2,
        20.0,
    )
    assert llm.stream_include_usage is True
    assert llm.api_key is None
