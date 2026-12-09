"""Prometheus metrics around any language model provider (TASK-13.02, ADR-055).

``MeteredLLM`` wraps the provider the app uses and records, for every call (answers and
follow-up rewrites alike):

* ``cortex_llm_request_seconds{model, call, outcome}``: from the call to its end, the
  provider's own retries included. ``call`` is ``complete`` or ``stream``; ``outcome`` is
  ``ok``, ``unavailable`` (temporary), ``request_error`` (permanent), ``cancelled`` (the
  caller stopped waiting, e.g. the client went away, or a stream was closed early) or
  ``error`` (anything else: a bug, counted rather than hidden).
* ``cortex_llm_tokens_total{model, kind}``: the prompt and completion tokens the service
  reported (nothing when it reports no usage).

``model`` is the configured model name (a fixed value), not the one the service echoes,
which may name a dated version and would add series without warning. Nothing about the
messages or the answer is recorded.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Sequence

from app.core.metrics import LLM_REQUEST_SECONDS, LLM_TOKENS
from app.rag.llm.base import (
    ChatMessage,
    Completion,
    Delta,
    LLMProvider,
    LLMRequestError,
    LLMUnavailableError,
)


def _outcome(error: BaseException) -> str:
    if isinstance(error, LLMUnavailableError):
        return "unavailable"
    if isinstance(error, LLMRequestError):
        return "request_error"
    if isinstance(error, asyncio.CancelledError | GeneratorExit):
        return "cancelled"
    return "error"  # a bug in a provider: still counted, never hidden


class MeteredLLM:
    def __init__(self, inner: LLMProvider) -> None:
        self._inner = inner

    @property
    def inner(self) -> LLMProvider:
        return self._inner

    @property
    def model(self) -> str:
        return self._inner.model

    def _record(self, call: str, outcome: str, started: float) -> None:
        LLM_REQUEST_SECONDS.labels(model=self.model, call=call, outcome=outcome).observe(
            time.perf_counter() - started
        )

    def _count_tokens(self, completion: Completion) -> None:
        if completion.usage is None:
            return
        LLM_TOKENS.labels(model=self.model, kind="prompt").inc(completion.usage.prompt_tokens)
        LLM_TOKENS.labels(model=self.model, kind="completion").inc(
            completion.usage.completion_tokens
        )

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> Completion:
        started = time.perf_counter()
        try:
            completion = await self._inner.complete(
                messages, max_tokens=max_tokens, temperature=temperature
            )
        except BaseException as error:
            self._record("complete", _outcome(error), started)
            raise
        self._record("complete", "ok", started)
        self._count_tokens(completion)
        return completion

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> AsyncIterator[Delta | Completion]:
        started = time.perf_counter()
        outcome = "cancelled"  # until the final Completion arrives or an error says otherwise
        try:
            async for item in self._inner.stream(
                messages, max_tokens=max_tokens, temperature=temperature
            ):
                if isinstance(item, Completion):
                    outcome = "ok"
                    self._count_tokens(item)
                yield item
        except BaseException as error:
            # Closing the stream after its final Completion is a normal end, not a cancel.
            if outcome != "ok":
                outcome = _outcome(error)
            raise
        finally:
            self._record("stream", outcome, started)

    async def aclose(self) -> None:
        await self._inner.aclose()
