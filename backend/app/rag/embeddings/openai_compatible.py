"""Embeddings from any OpenAI-compatible HTTP API (``POST {base_url}/embeddings``)
(TASK-07.01).

* Texts are sent in batches of ``embeddings.batch_size``; vectors come back in input order
  (the response's ``index`` is used, not its position).
* Each request has a timeout. 429, 5xx, timeouts and connection errors are retried up to
  ``max_retries`` times with exponential backoff and full jitter, waiting at least what
  ``Retry-After`` asks (capped at ``retry_max_wait_seconds``). Then
  ``EmbeddingUnavailableError``.
* Any other 4xx (bad key, unknown model, input too long) and malformed responses raise
  ``EmbeddingRequestError`` at once.
* The API key is sent as a bearer token and never logged or put in an error message;
  neither are the texts.
"""

import random
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import anyio
import httpx

from app.core.logging import get_logger
from app.rag.embeddings.base import (
    EmbeddingRequestError,
    EmbeddingUnavailableError,
    Vector,
    check_vectors,
)

logger = get_logger("cortex.embeddings")

RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})
BACKOFF_BASE_SECONDS = 0.5


class OpenAICompatibleProvider:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        dimensions: int,
        api_key: str | None = None,
        batch_size: int = 32,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        retry_max_wait_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            timeout=timeout_seconds,
            transport=transport,
        )
        self._model = model
        self._dimensions = dimensions
        self._batch_size = batch_size
        self._max_retries = max_retries
        self._max_wait = retry_max_wait_seconds
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 (backoff jitter, not security)

    @property
    def model(self) -> str:
        return self._model

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        vectors: list[Vector] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            vectors.extend(await self._embed_batch(batch))
        return vectors

    async def embed_query(self, text: str) -> Vector:
        return (await self._embed_batch([text]))[0]

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _embed_batch(self, batch: list[str]) -> list[Vector]:
        payload = {"model": self._model, "input": batch}
        for attempt in range(self._max_retries + 1):
            last = attempt == self._max_retries
            try:
                response = await self._client.post("embeddings", json=payload)
            except httpx.TimeoutException as exc:
                if last:
                    raise EmbeddingUnavailableError("The embedding service timed out.") from exc
                await self._wait(attempt, None, reason="timeout")
                continue
            except httpx.TransportError as exc:
                if last:
                    raise EmbeddingUnavailableError(
                        "The embedding service could not be reached."
                    ) from exc
                await self._wait(attempt, None, reason="connection")
                continue
            if response.status_code in RETRYABLE_STATUS:
                if last:
                    raise EmbeddingUnavailableError(
                        f"The embedding service is unavailable (HTTP {response.status_code})."
                    )
                await self._wait(attempt, response, reason=str(response.status_code))
                continue
            if response.status_code >= 400:
                raise EmbeddingRequestError(
                    f"The embedding service refused the request (HTTP {response.status_code})."
                )
            return self._vectors(response, len(batch))
        raise AssertionError("unreachable")  # pragma: no cover

    def _vectors(self, response: httpx.Response, count: int) -> list[Vector]:
        try:
            data: Any = response.json()["data"]
            ordered = sorted(data, key=lambda item: int(item["index"]))
            vectors = [item["embedding"] for item in ordered]
        except (ValueError, KeyError, TypeError) as exc:
            raise EmbeddingRequestError(
                "The embedding service returned a response that is not in the expected format."
            ) from exc
        return check_vectors(vectors, count, self._dimensions)

    async def _wait(self, attempt: int, response: httpx.Response | None, *, reason: str) -> None:
        delay = self._rng.uniform(0, min(self._max_wait, BACKOFF_BASE_SECONDS * 2**attempt))
        asked = _retry_after(response)
        if asked is not None:
            delay = max(delay, min(asked, self._max_wait))
        logger.warning(
            "embeddings.retry", reason=reason, attempt=attempt + 1, wait_seconds=round(delay, 2)
        )
        await self._sleep(delay)


def _retry_after(response: httpx.Response | None) -> float | None:
    """Seconds from a numeric Retry-After header (HTTP dates are rare here: ignored).

    A negative or NaN value needs no special case: the caller takes
    ``max(backoff, min(value, cap))``, which such a value can never win."""
    if response is None:
        return None
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None
