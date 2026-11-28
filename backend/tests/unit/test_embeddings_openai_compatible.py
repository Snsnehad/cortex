"""The OpenAI-compatible embedding provider against a mocked HTTP API (TASK-07.01)."""

import json
import random
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import structlog

from app.rag.embeddings import EmbeddingRequestError, EmbeddingUnavailableError
from app.rag.embeddings.openai_compatible import OpenAICompatibleProvider

pytestmark = pytest.mark.anyio

DIMS = 4
KEY = "sk-test-not-a-real-key-123"
Handler = Callable[[httpx.Request], httpx.Response]


def ok(request: httpx.Request, *, reverse: bool = False, dims: int = DIMS) -> httpx.Response:
    texts = json.loads(request.content)["input"]
    data = [
        {"index": i, "embedding": [float(len(t))] + [0.0] * (dims - 1)} for i, t in enumerate(texts)
    ]
    if reverse:
        data.reverse()
    return httpx.Response(200, json={"data": data, "model": "m"})


class Api:
    """A scripted API: each call takes the next handler (the last one repeats)."""

    def __init__(self, *handlers: Handler) -> None:
        self.handlers = list(handlers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        handler = self.handlers.pop(0) if len(self.handlers) > 1 else self.handlers[0]
        return handler(request)

    def inputs(self) -> list[list[str]]:
        return [json.loads(r.content)["input"] for r in self.requests]


class Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def provider(api: Api, sleeps: Sleeps | None = None, **options: Any) -> OpenAICompatibleProvider:
    settings: dict[str, Any] = {
        "base_url": "https://embeddings.example/v1",
        "model": "text-embedding-test",
        "dimensions": DIMS,
        "api_key": KEY,
        "batch_size": 2,
        "max_retries": 2,
        "retry_max_wait_seconds": 10.0,
        **options,
    }
    return OpenAICompatibleProvider(
        **settings,
        transport=httpx.MockTransport(api),
        sleep=sleeps or Sleeps(),
        rng=random.Random(3),
    )


def status(code: int, **headers: str) -> Handler:
    return lambda request: httpx.Response(code, headers=headers, json={"error": "x"})


def timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


def refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


# --- the happy path -------------------------------------------------------------------------


async def test_texts_are_sent_in_batches_and_come_back_in_order() -> None:
    api = Api(lambda r: ok(r, reverse=True))  # the API lists results out of order
    texts = ["a", "bb", "ccc", "dddd", "eeeee"]

    vectors = await provider(api).embed_documents(texts)

    assert api.inputs() == [["a", "bb"], ["ccc", "dddd"], ["eeeee"]]
    assert [v[0] for v in vectors] == [1.0, 2.0, 3.0, 4.0, 5.0]  # by index, not position


async def test_the_request_names_the_model_and_carries_the_key() -> None:
    api = Api(ok)
    await provider(api).embed_query("question")

    [request] = api.requests
    assert request.url == "https://embeddings.example/v1/embeddings"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {"model": "text-embedding-test", "input": ["question"]}


async def test_no_key_no_authorization_header() -> None:
    api = Api(ok)
    await provider(api, api_key=None).embed_query("q")
    assert "Authorization" not in api.requests[0].headers


async def test_nothing_to_embed_sends_nothing() -> None:
    api = Api(ok)
    assert await provider(api).embed_documents([]) == []
    assert api.requests == []


# --- retries --------------------------------------------------------------------------------


@pytest.mark.parametrize("failure", [status(429), status(500), status(503), timeout, refused])
async def test_temporary_failures_are_retried(failure: Handler) -> None:
    api = Api(failure, ok)
    sleeps = Sleeps()

    vectors = await provider(api, sleeps).embed_documents(["x"])

    assert len(api.requests) == 2
    assert len(sleeps.delays) == 1
    assert vectors == [[1.0, 0.0, 0.0, 0.0]]


@pytest.mark.parametrize("failure", [status(429), status(502), timeout, refused])
async def test_retries_run_out(failure: Handler) -> None:
    api = Api(failure)
    sleeps = Sleeps()

    with pytest.raises(EmbeddingUnavailableError):
        await provider(api, sleeps, max_retries=2).embed_documents(["x"])

    assert len(api.requests) == 3  # the first try and two retries
    assert len(sleeps.delays) == 2


async def test_retry_after_is_honoured_up_to_the_cap() -> None:
    sleeps = Sleeps()
    await provider(Api(status(429, **{"Retry-After": "7"}), ok), sleeps).embed_documents(["x"])
    await provider(Api(status(429, **{"Retry-After": "500"}), ok), sleeps).embed_documents(["x"])
    await provider(Api(status(429, **{"Retry-After": "soon"}), ok), sleeps).embed_documents(["x"])
    await provider(Api(status(429, **{"Retry-After": "-5"}), ok), sleeps).embed_documents(["x"])
    await provider(Api(status(429, **{"Retry-After": "nan"}), ok), sleeps).embed_documents(["x"])

    assert sleeps.delays[0] >= 7
    assert sleeps.delays[1] == 10.0  # capped at retry_max_wait_seconds
    assert all(0 <= d <= 0.5 for d in sleeps.delays[2:])  # unusable values: plain backoff


async def test_backoff_grows_but_stays_under_the_cap() -> None:
    sleeps = Sleeps()
    with pytest.raises(EmbeddingUnavailableError):
        await provider(
            Api(status(500)), sleeps, max_retries=6, retry_max_wait_seconds=3.0
        ).embed_documents(["x"])
    ceilings = [min(3.0, 0.5 * 2**attempt) for attempt in range(6)]
    assert all(0 <= d <= c for d, c in zip(sleeps.delays, ceilings, strict=True))


# --- permanent failures ---------------------------------------------------------------------


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
async def test_a_refused_request_is_not_retried(code: int) -> None:
    api = Api(status(code))
    with pytest.raises(EmbeddingRequestError) as caught:
        await provider(api).embed_documents(["x"])
    assert len(api.requests) == 1
    assert str(code) in caught.value.message


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"nothing": []}),
        httpx.Response(200, json={"data": [{"embedding": [1.0, 2.0, 3.0, 4.0]}]}),  # no index
        httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0]}]}),  # 2 dims
        httpx.Response(200, json={"data": []}),  # no vector for the text
    ],
)
async def test_a_malformed_response_is_a_request_error(response: httpx.Response) -> None:
    with pytest.raises(EmbeddingRequestError):
        await provider(Api(lambda r: response)).embed_documents(["x"])


# --- nothing secret leaks -------------------------------------------------------------------


async def test_neither_the_key_nor_the_text_appears_in_errors_or_logs() -> None:
    secret_text = "CONFIDENTIAL merger terms"
    with structlog.testing.capture_logs() as logs, pytest.raises(EmbeddingRequestError) as caught:
        await provider(Api(status(500), status(401))).embed_documents([secret_text])
    everything = str(logs) + str(caught.value) + repr(caught.value)
    assert KEY not in everything
    assert "CONFIDENTIAL" not in everything
    assert any(entry["event"] == "embeddings.retry" for entry in logs)
