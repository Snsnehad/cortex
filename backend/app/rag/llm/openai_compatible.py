"""Chat completions from any OpenAI-compatible HTTP API (``POST {base_url}/chat/completions``):
OpenAI, Azure-style gateways, Groq, Together, OpenRouter, vLLM, Ollama, LM Studio ...
(TASK-10.01).

* ``complete``: one request; 429, 5xx, timeouts and connection errors are retried up to
  ``max_retries`` times (backoff with jitter, honouring ``Retry-After``, ``app.core.retry``),
  then ``LLMUnavailableError``. Other 4xx and malformed responses: ``LLMRequestError`` at
  once.
* ``stream``: server-sent events. Opening the stream is retried like ``complete``; once the
  first piece of text has been handed out, nothing is retried (the caller has shown it): a
  failure then raises ``LLMUnavailableError``. Usage is asked for with
  ``stream_options.include_usage`` (``llm.stream_include_usage``; turn it off for a server
  that rejects the option); a stream that ends without ``[DONE]`` is an error, not a short
  answer.
* Timeouts: ``timeout_seconds`` for a whole ``complete`` request is httpx's per-operation
  limit (connect, each read); for a stream it bounds the wait for each next piece.
* The key is sent as a bearer token. Messages, answers and the key are never logged or put
  in error messages; the logs carry the model, token counts, latency and retries.
"""

import json
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any

import anyio
import httpx

from app.core.logging import get_logger
from app.core.retry import RETRYABLE_STATUS, backoff_delay
from app.rag.llm.base import (
    ChatMessage,
    Completion,
    Delta,
    LLMRequestError,
    LLMUnavailableError,
    Usage,
    check_request,
)

logger = get_logger("cortex.llm")

CONNECT_TIMEOUT_SECONDS = 10.0
MODEL_NAME_MAX = 120  # messages.model, usage_events.model
MALFORMED = "The language model service returned a response that is not in the expected format."


class OpenAICompatibleLLM:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout_seconds: float = 60.0,
        max_output_tokens: int = 1024,
        temperature: float = 0.1,
        max_retries: int = 2,
        retry_max_wait_seconds: float = 20.0,
        stream_include_usage: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            timeout=httpx.Timeout(
                timeout_seconds, connect=min(CONNECT_TIMEOUT_SECONDS, timeout_seconds)
            ),
            transport=transport,
        )
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._temperature = temperature
        self._max_retries = max_retries
        self._max_wait = retry_max_wait_seconds
        self._stream_include_usage = stream_include_usage
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 (backoff jitter, not security)

    @property
    def model(self) -> str:
        return self._model

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- whole answers ----------------------------------------------------------------------

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> Completion:
        payload = self._payload(messages, max_tokens, temperature, stream=False)
        started = time.perf_counter()
        for attempt in range(self._max_retries + 1):
            last = attempt == self._max_retries
            try:
                response = await self._client.post("chat/completions", json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if last:
                    raise _unreachable(exc) from exc
                await self._wait(attempt, None, reason=_reason(exc))
                continue
            if response.status_code in RETRYABLE_STATUS and not last:
                await self._wait(attempt, response, reason=str(response.status_code))
                continue
            _raise_for_status(response)
            completion = self._parse(response, started)
            self._log_done(completion, streamed=False, attempts=attempt + 1)
            return completion
        raise AssertionError("unreachable")  # pragma: no cover

    def _parse(self, response: httpx.Response, started: float) -> Completion:
        try:
            body: Any = response.json()
            choice = body["choices"][0]
            text = choice["message"].get("content") or ""
            if not isinstance(text, str):
                raise TypeError("content is not text")
            finish_reason = choice.get("finish_reason")
            model = body.get("model") or self._model
            usage = _usage(body.get("usage"))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMRequestError(MALFORMED) from exc
        return Completion(
            text=_storable(text),
            model=_storable(str(model))[:MODEL_NAME_MAX],
            usage=usage,
            finish_reason=finish_reason,
            latency_ms=_ms(started),
        )

    # --- streams ----------------------------------------------------------------------------

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> AsyncIterator[Delta | Completion]:
        payload = self._payload(messages, max_tokens, temperature, stream=True)
        started = time.perf_counter()
        for attempt in range(self._max_retries + 1):
            last = attempt == self._max_retries
            try:
                async with self._client.stream("POST", "chat/completions", json=payload) as resp:
                    if resp.status_code in RETRYABLE_STATUS and not last:
                        await resp.aread()
                        await self._wait(attempt, resp, reason=str(resp.status_code))
                        continue
                    if resp.status_code >= 400:
                        await resp.aread()
                        _raise_for_status(resp)
                    async for item in self._events(resp, started, attempt + 1):
                        yield item
                    return
            except _OpeningFailedError as failure:
                exc = failure.cause
                if last:
                    raise _unreachable(exc) from exc
                await self._wait(attempt, None, reason=_reason(exc))
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if last:
                    raise _unreachable(exc) from exc
                await self._wait(attempt, None, reason=_reason(exc))
        raise AssertionError("unreachable")  # pragma: no cover

    async def _events(
        self, response: httpx.Response, started: float, attempts: int
    ) -> AsyncIterator[Delta | Completion]:
        parts: list[str] = []
        finish_reason: str | None = None
        model = self._model
        usage: Usage | None = None
        done = False
        lines = response.aiter_lines()
        while True:
            try:
                line = await anext(lines)
            except StopAsyncIteration:
                break
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if not parts:  # nothing handed out yet: the caller may retry the request
                    raise _OpeningFailedError(exc) from exc
                raise LLMUnavailableError(
                    "The language model service stopped in the middle of the answer."
                ) from exc
            if not line.startswith("data:"):
                continue  # blank separators, comments (": keep-alive"), event names
            data = line[len("data:") :].strip()
            if data == "[DONE]":
                done = True
                break
            try:
                event: Any = json.loads(data)
                if event.get("error"):
                    raise LLMUnavailableError(
                        "The language model service reported an error in the middle of the answer."
                    )
                model = event.get("model") or model
                usage = _usage(event.get("usage")) or usage
                for choice in event.get("choices") or []:
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        if not isinstance(piece, str):
                            raise TypeError("content is not text")
                        if piece := _storable(piece):
                            parts.append(piece)
                            yield Delta(piece)
                    finish_reason = choice.get("finish_reason") or finish_reason
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise LLMRequestError(MALFORMED) from exc
        if not done:
            raise LLMUnavailableError("The language model service ended the answer abruptly.")
        completion = Completion(
            text="".join(parts),
            model=_storable(str(model))[:MODEL_NAME_MAX],
            usage=usage,
            finish_reason=finish_reason,
            latency_ms=_ms(started),
        )
        self._log_done(completion, streamed=True, attempts=attempts)
        yield completion

    # --- shared -----------------------------------------------------------------------------

    def _payload(
        self,
        messages: Sequence[ChatMessage],
        max_tokens: int | None,
        temperature: float | None,
        *,
        stream: bool,
    ) -> dict[str, Any]:
        check_request(messages, max_tokens)
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "max_tokens": max_tokens if max_tokens is not None else self._max_output_tokens,
            "temperature": temperature if temperature is not None else self._temperature,
            "stream": stream,
        }
        if stream and self._stream_include_usage:
            payload["stream_options"] = {"include_usage": True}
        return payload

    async def _wait(self, attempt: int, response: httpx.Response | None, *, reason: str) -> None:
        delay = backoff_delay(attempt, response, max_wait=self._max_wait, rng=self._rng)
        logger.warning(
            "llm.retry", reason=reason, attempt=attempt + 1, wait_seconds=round(delay, 2)
        )
        await self._sleep(delay)

    def _log_done(self, completion: Completion, *, streamed: bool, attempts: int) -> None:
        usage = completion.usage
        logger.info(
            "llm.completed",
            model=completion.model,
            streamed=streamed,
            attempts=attempts,
            latency_ms=completion.latency_ms,
            finish_reason=completion.finish_reason,
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
        )


class _OpeningFailedError(Exception):
    """A stream failed before any text was handed out (so the request may be retried)."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self.cause = cause


def _raise_for_status(response: httpx.Response) -> None:
    code = response.status_code
    if code in RETRYABLE_STATUS:
        raise LLMUnavailableError(f"The language model service is unavailable (HTTP {code}).")
    if code >= 400:
        raise LLMRequestError(f"The language model service refused the request (HTTP {code}).")


def _unreachable(exc: Exception) -> LLMUnavailableError:
    if isinstance(exc, httpx.TimeoutException):
        return LLMUnavailableError("The language model service timed out.")
    return LLMUnavailableError("The language model service could not be reached.")


def _reason(exc: Exception) -> str:
    return "timeout" if isinstance(exc, httpx.TimeoutException) else "connection"


def _usage(raw: Any) -> Usage | None:
    if not raw:
        return None
    prompt, completion = int(raw["prompt_tokens"]), int(raw["completion_tokens"])
    if prompt < 0 or completion < 0:
        raise ValueError("negative token count")
    return Usage(prompt_tokens=prompt, completion_tokens=completion)


def _storable(text: str) -> str:
    """Without NUL, which PostgreSQL text refuses: one in an answer would lose the answer."""
    return text.replace("\x00", "")


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)
