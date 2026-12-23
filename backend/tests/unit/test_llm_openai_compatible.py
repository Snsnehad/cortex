"""The OpenAI-compatible LLM provider against a mocked HTTP API (TASK-10.01): requests,
answers, usage, retries, streams and their failure modes, and what is never logged."""

import json
import random
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
import structlog

from app.rag.llm import (
    ChatMessage,
    Completion,
    Delta,
    LLMProvider,
    LLMRequestError,
    LLMUnavailableError,
    OpenAICompatibleLLM,
    Usage,
)

pytestmark = pytest.mark.anyio

KEY = "sk-test-not-a-real-key-456"
SECRET_QUESTION = "What is the merger code for project Falcon?"
MESSAGES = [
    ChatMessage("system", "Answer from the sources only."),
    ChatMessage("user", SECRET_QUESTION),
]
Handler = Callable[[httpx.Request], httpx.Response]


def answer(
    text: str | None = "Payday is the last working day.",
    *,
    usage: dict[str, int] | None = None,
    finish_reason: str = "stop",
    model: str = "gpt-test-2026-01-01",
) -> Handler:
    body: dict[str, Any] = {
        "model": model,
        "choices": [
            {"message": {"role": "assistant", "content": text}, "finish_reason": finish_reason}
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return lambda request: httpx.Response(200, json=body)


def status(code: int, **headers: str) -> Handler:
    return lambda request: httpx.Response(code, headers=headers, json={"error": {"message": "x"}})


def timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


def refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


class Api:
    """A scripted API: each call takes the next handler (the last one repeats)."""

    def __init__(self, *handlers: Handler) -> None:
        self.handlers = list(handlers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        handler = self.handlers.pop(0) if len(self.handlers) > 1 else self.handlers[0]
        return handler(request)

    def payload(self, index: int = 0) -> Any:
        return json.loads(self.requests[index].content)


class Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def llm(api: Api, sleeps: Sleeps | None = None, **options: Any) -> OpenAICompatibleLLM:
    settings: dict[str, Any] = {
        "base_url": "https://llm.example/v1/",
        "model": "gpt-test",
        "api_key": KEY,
        "max_output_tokens": 300,
        "temperature": 0.2,
        "max_retries": 2,
        "retry_max_wait_seconds": 10.0,
        **options,
    }
    return OpenAICompatibleLLM(
        **settings,
        transport=httpx.MockTransport(api),
        sleep=sleeps or Sleeps(),
        rng=random.Random(5),
    )


# --- complete -------------------------------------------------------------------------------


async def test_a_completion_sends_the_conversation_and_reports_the_answer() -> None:
    api = Api(answer(usage={"prompt_tokens": 42, "completion_tokens": 7}))

    completion = await llm(api).complete(MESSAGES)

    request = api.requests[0]
    assert str(request.url) == "https://llm.example/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert api.payload() == {
        "model": "gpt-test",
        "messages": [
            {"role": "system", "content": "Answer from the sources only."},
            {"role": "user", "content": SECRET_QUESTION},
        ],
        "max_tokens": 300,
        "temperature": 0.2,
        "stream": False,
    }
    assert completion.text == "Payday is the last working day."
    assert completion.model == "gpt-test-2026-01-01"  # as the service reports it
    assert completion.usage == Usage(prompt_tokens=42, completion_tokens=7)
    assert completion.usage.total_tokens == 49
    assert (completion.finish_reason, completion.truncated) == ("stop", False)
    assert completion.latency_ms >= 0


async def test_options_per_call_override_the_defaults_even_when_zero() -> None:
    api = Api(answer())
    await llm(api).complete(MESSAGES, max_tokens=5, temperature=0.0)
    assert (api.payload()["max_tokens"], api.payload()["temperature"]) == (5, 0.0)


async def test_no_key_sends_no_authorization_header() -> None:
    api = Api(answer())
    await llm(api, api_key=None).complete(MESSAGES)
    assert "Authorization" not in api.requests[0].headers


async def test_missing_usage_and_a_cut_answer_are_reported() -> None:
    completion = await llm(Api(answer(finish_reason="length"))).complete(MESSAGES)
    assert completion.usage is None
    assert completion.truncated


async def test_an_empty_answer_is_empty_text_and_the_model_falls_back_to_the_asked_one() -> None:
    body = {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}
    completion = await llm(Api(lambda r: httpx.Response(200, json=body))).complete(MESSAGES)
    assert (completion.text, completion.model) == ("", "gpt-test")


async def test_no_messages_is_refused_before_any_request() -> None:
    api = Api(answer())
    with pytest.raises(LLMRequestError, match="message"):
        await llm(api).complete([])
    with pytest.raises(LLMRequestError, match="max_tokens"):
        await llm(api).complete(MESSAGES, max_tokens=0)
    with pytest.raises(LLMRequestError, match="max_tokens"):
        await collect(llm(api).stream(MESSAGES, max_tokens=0))
    assert api.requests == []


# --- retries --------------------------------------------------------------------------------


async def test_a_rate_limit_is_retried_after_the_time_asked() -> None:
    sleeps = Sleeps()
    api = Api(status(429, **{"Retry-After": "3"}), answer())

    completion = await llm(api, sleeps).complete(MESSAGES)

    assert completion.text == "Payday is the last working day."
    assert len(api.requests) == 2
    assert len(sleeps.delays) == 1
    assert sleeps.delays[0] >= 3


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (timeout, "timed out"),
        (refused, "could not be reached"),
        (status(503), "HTTP 503"),
        (status(500), "HTTP 500"),
    ],
)
async def test_temporary_failures_are_retried_then_reported_as_unavailable(
    handler: Handler, message: str
) -> None:
    sleeps = Sleeps()
    api = Api(handler)

    with pytest.raises(LLMUnavailableError, match=message):
        await llm(api, sleeps).complete(MESSAGES)

    assert len(api.requests) == 3  # 1 + max_retries
    assert len(sleeps.delays) == 2
    assert all(0 <= d <= 10.0 for d in sleeps.delays)


async def test_retries_can_be_switched_off() -> None:
    api = Api(status(503))
    with pytest.raises(LLMUnavailableError):
        await llm(api, max_retries=0).complete(MESSAGES)
    assert len(api.requests) == 1


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
async def test_a_refused_request_is_not_retried(code: int) -> None:
    sleeps = Sleeps()
    api = Api(status(code))

    with pytest.raises(LLMRequestError, match=f"HTTP {code}"):
        await llm(api, sleeps).complete(MESSAGES)

    assert (len(api.requests), sleeps.delays) == (1, [])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>gateway</html>"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"error": "nope"}),
        httpx.Response(200, json={"choices": [{"message": {"content": ["parts"]}}]}),
        httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "x"}}],
                "usage": {"prompt_tokens": -1, "completion_tokens": 2},
            },
        ),
        httpx.Response(
            200, json={"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 1}}
        ),
    ],
)
async def test_a_malformed_response_is_a_request_error(response: httpx.Response) -> None:
    api = Api(lambda r: response)
    with pytest.raises(LLMRequestError, match="expected format"):
        await llm(api).complete(MESSAGES)
    assert len(api.requests) == 1


def test_timeouts_come_from_the_settings_with_a_shorter_connect_limit() -> None:
    long = llm(Api(answer()), timeout_seconds=60)._client.timeout
    short = llm(Api(answer()), timeout_seconds=4)._client.timeout
    assert (long.read, long.connect) == (60, 10)
    assert (short.read, short.connect) == (4, 4)


# --- what is never logged -------------------------------------------------------------------


async def test_the_key_the_question_and_the_answer_are_never_logged() -> None:
    secret_answer = "The merger code is BLUE-HERON-7."
    api = Api(
        status(503),
        answer(secret_answer, usage={"prompt_tokens": 9, "completion_tokens": 6}),
    )
    with structlog.testing.capture_logs() as logs:
        await llm(api).complete(MESSAGES)
        failing = llm(Api(status(401)))
        with pytest.raises(LLMRequestError) as caught:
            await failing.complete(MESSAGES)

    text = str(logs) + str(caught.value)
    for secret in (KEY, "Falcon", "BLUE-HERON"):
        assert secret not in text
    done = next(e for e in logs if e["event"] == "llm.completed")
    assert (done["prompt_tokens"], done["completion_tokens"], done["attempts"]) == (9, 6, 2)
    assert any(e["event"] == "llm.retry" for e in logs)


async def test_what_the_database_cannot_store_is_removed_from_a_completion() -> None:
    body = {
        "model": "m\x00" + "x" * 300,
        "choices": [{"message": {"content": "Pay\x00day"}, "finish_reason": "stop"}],
    }

    done = await llm(Api(lambda request: httpx.Response(200, json=body))).complete(MESSAGES)

    assert done.text == "Payday"
    assert done.model == "m" + "x" * 119


async def test_what_the_database_cannot_store_is_removed_from_a_stream() -> None:
    events = [chunk("Pay\x00"), chunk("\x00"), chunk("day", finish="stop")]
    for event in events:
        event["model"] = "m\x00" + "x" * 300

    *pieces, final = await collect(llm(Api(streamed(sse(*events)))).stream(MESSAGES))

    assert pieces == [Delta("Pay"), Delta("day")]
    assert isinstance(final, Completion)
    assert (final.text, final.model) == ("Payday", "m" + "x" * 119)


# --- streams --------------------------------------------------------------------------------


def chunk(content: str | None = None, *, finish: str | None = None, **extra: Any) -> dict[str, Any]:
    delta = {} if content is None else {"content": content}
    return {
        "model": "gpt-test-2026-01-01",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        **extra,
    }


def sse(*events: dict[str, Any] | str, done: bool = True) -> bytes:
    lines = [e if isinstance(e, str) else f"data: {json.dumps(e)}\n\n" for e in events]
    if done:
        lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def streamed(body: bytes) -> Handler:
    return lambda request: httpx.Response(
        200, content=body, headers={"content-type": "text/event-stream"}
    )


class Breaking(httpx.AsyncByteStream):
    """Hands out ``parts`` then fails like a dropped connection."""

    def __init__(self, *parts: bytes) -> None:
        self.parts = parts

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            yield part
        raise httpx.ReadError("connection reset")


def breaking(*parts: bytes) -> Handler:
    return lambda request: httpx.Response(200, stream=Breaking(*parts))


USAGE_CHUNK = {
    "model": "gpt-test-2026-01-01",
    "choices": [],
    "usage": {"prompt_tokens": 30, "completion_tokens": 3},
}
GOOD_STREAM = sse(
    chunk(""),  # the role-only first chunk of some servers
    ": keep-alive\n\n",
    chunk("Payday"),
    chunk(" is"),
    chunk(" Friday.", finish="stop"),
    USAGE_CHUNK,
)


async def collect(stream: AsyncIterator[Delta | Completion]) -> list[Delta | Completion]:
    return [item async for item in stream]


async def test_a_stream_hands_out_pieces_then_the_whole_answer() -> None:
    api = Api(streamed(GOOD_STREAM))

    items = await collect(llm(api).stream(MESSAGES, max_tokens=50))

    assert items[:-1] == [Delta("Payday"), Delta(" is"), Delta(" Friday.")]
    final = items[-1]
    assert isinstance(final, Completion)
    assert final.text == "Payday is Friday."
    assert final.usage == Usage(prompt_tokens=30, completion_tokens=3)
    assert (final.model, final.finish_reason) == ("gpt-test-2026-01-01", "stop")
    payload = api.payload()
    assert (payload["stream"], payload["max_tokens"]) == (True, 50)
    assert payload["stream_options"] == {"include_usage": True}


async def test_the_finish_reason_survives_later_chunks() -> None:
    """Some servers send more chunks (empty, finish_reason null) after the finishing one."""
    body = sse(chunk("Cut", finish="length"), chunk(None), USAGE_CHUNK)
    items = await collect(llm(Api(streamed(body))).stream(MESSAGES))
    final = items[-1]
    assert isinstance(final, Completion)
    assert (final.finish_reason, final.truncated) == ("length", True)


async def test_usage_in_streams_can_be_left_out() -> None:
    api = Api(streamed(sse(chunk("Hi", finish="stop"))))
    items = await collect(llm(api, stream_include_usage=False).stream(MESSAGES))
    assert "stream_options" not in api.payload()
    final = items[-1]
    assert isinstance(final, Completion)
    assert final.usage is None


async def test_opening_a_stream_is_retried_like_a_completion() -> None:
    sleeps = Sleeps()
    api = Api(status(503), refused, streamed(GOOD_STREAM))

    items = await collect(llm(api, sleeps).stream(MESSAGES))

    assert len(api.requests) == 3
    assert len(sleeps.delays) == 2
    final = items[-1]
    assert isinstance(final, Completion)
    assert final.text == "Payday is Friday."


async def test_a_stream_that_breaks_before_any_text_is_retried() -> None:
    api = Api(breaking(sse(chunk(""), done=False)), streamed(GOOD_STREAM))
    items = await collect(llm(api).stream(MESSAGES))
    assert len(api.requests) == 2
    assert [i.text for i in items if isinstance(i, Delta)] == ["Payday", " is", " Friday."]


async def test_a_stream_that_breaks_after_text_is_not_retried() -> None:
    """The caller has already shown the first words: retrying would repeat them."""
    api = Api(breaking(sse(chunk("Payday"), done=False)), streamed(GOOD_STREAM))
    seen: list[Delta | Completion] = []

    async def read_all() -> None:
        async for item in llm(api).stream(MESSAGES):
            seen.append(item)

    with pytest.raises(LLMUnavailableError, match="middle of the answer"):
        await read_all()

    assert seen == [Delta("Payday")]
    assert len(api.requests) == 1


@pytest.mark.parametrize(
    ("body", "error", "message"),
    [
        (sse(chunk("Pay"), done=False), LLMUnavailableError, "abruptly"),
        (sse(chunk("Pay"), {"error": {"message": "overloaded"}}), LLMUnavailableError, "error"),
        (sse(chunk("Pay"), "data: {not json\n\n"), LLMRequestError, "expected format"),
        (sse({"choices": [{"delta": {"content": 7}}]}), LLMRequestError, "expected format"),
    ],
)
async def test_a_broken_stream_raises(body: bytes, error: type[Exception], message: str) -> None:
    api = Api(streamed(body))
    with pytest.raises(error, match=message):
        await collect(llm(api).stream(MESSAGES))
    assert len(api.requests) == 1


async def test_a_refused_stream_is_not_retried() -> None:
    api = Api(status(401))
    with pytest.raises(LLMRequestError, match="HTTP 401"):
        await collect(llm(api).stream(MESSAGES))
    assert len(api.requests) == 1


async def test_a_stream_that_never_opens_is_unavailable_after_the_retries() -> None:
    api = Api(status(502))
    with pytest.raises(LLMUnavailableError, match="HTTP 502"):
        await collect(llm(api).stream(MESSAGES))
    assert len(api.requests) == 3


async def test_a_stream_that_keeps_breaking_before_text_is_unavailable() -> None:
    api = Api(breaking())
    with pytest.raises(LLMUnavailableError, match="could not be reached"):
        await collect(llm(api).stream(MESSAGES))
    assert len(api.requests) == 3


def test_the_provider_meets_the_contract() -> None:
    assert isinstance(llm(Api(answer())), LLMProvider)
