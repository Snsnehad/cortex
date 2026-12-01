"""The LLM provider contract (TASK-10.01).

A provider turns a list of chat messages into an answer, either whole (``complete``) or as
it is written (``stream``: text pieces, then the final ``Completion``). Both report the
model, token usage when the service gives it, why generation stopped and how long it took.

Errors, like the embeddings' (domain errors; the API maps them, e.g. to 503
``LLM_UNAVAILABLE`` in TASK-11.02):

* ``LLMUnavailableError``: temporary (timeouts, connection failures, 429/5xx after the
  retries, a stream cut off midway): worth retrying later.
* ``LLMRequestError``: permanent for this request and configuration (bad key, unknown model,
  a prompt the service refuses, a malformed response).

Providers never log or put into errors the messages, the answer or the API key.
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    model: str  # as the service reports it (may name a dated version of the one asked for)
    usage: Usage | None  # None: the service did not report it
    finish_reason: str | None  # "stop"; "length" means the answer was cut at max_tokens
    latency_ms: float

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"


@dataclass(frozen=True, slots=True)
class Delta:
    """A piece of the answer, as streamed."""

    text: str


class LLMError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class LLMUnavailableError(LLMError):
    """Temporary: worth retrying later."""


class LLMRequestError(LLMError):
    """Permanent for this request and configuration: retrying will not help."""


@runtime_checkable
class LLMProvider(Protocol):
    @property
    def model(self) -> str: ...

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> Completion:
        """The whole answer. ``None`` options take the provider's defaults (settings)."""
        ...

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> AsyncIterator[Delta | Completion]:
        """``Delta`` pieces as they are written, then exactly one ``Completion`` (its text
        is the whole answer) as the last item."""
        ...

    async def aclose(self) -> None: ...


def check_request(messages: Sequence[ChatMessage], max_tokens: int | None) -> None:
    if not messages:
        raise LLMRequestError("At least one message is required.")
    if max_tokens is not None and max_tokens < 1:
        raise LLMRequestError("max_tokens must be at least 1.")
