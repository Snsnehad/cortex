"""A scripted LLM for tests and for local runs without an API key (TASK-10.01).

Each call takes the next item of the script: a string (the answer), a function of the
messages (returning the answer), or an exception (raised, e.g. ``LLMUnavailableError`` to
test failure paths). When the script is used up, ``default`` answers. Every call is
recorded (``calls``) so tests can assert what was sent. Usage counts words, so cost code
gets deterministic numbers. Streams hand out the answer word by word.

Staging and production refuse ``llm.provider=fake`` (settings).
"""

from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from dataclasses import dataclass

from app.rag.llm.base import ChatMessage, Completion, Delta, Usage, check_request

Responder = Callable[[Sequence[ChatMessage]], str]
ScriptItem = str | Responder | BaseException

DEFAULT_ANSWER = "This is a scripted answer from the fake language model."


@dataclass(frozen=True, slots=True)
class FakeCall:
    messages: tuple[ChatMessage, ...]
    max_tokens: int | None
    temperature: float | None
    streamed: bool


class FakeLLM:
    def __init__(
        self,
        script: Iterable[ScriptItem] = (),
        *,
        default: ScriptItem = DEFAULT_ANSWER,
        model: str = "fake-llm",
        finish_reason: str = "stop",
    ) -> None:
        self._script = list(script)
        self._default = default
        self._model = model
        self._finish_reason = finish_reason
        self.calls: list[FakeCall] = []
        self.closed = False

    @property
    def model(self) -> str:
        return self._model

    def queue(self, *items: ScriptItem) -> None:
        self._script.extend(items)

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> Completion:
        text = self._answer(messages, max_tokens, temperature, streamed=False)
        return self._completion(messages, text)

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> AsyncIterator[Delta | Completion]:
        text = self._answer(messages, max_tokens, temperature, streamed=True)
        words = text.split(" ")
        for i, word in enumerate(words):
            yield Delta(word if i == 0 else " " + word)
        yield self._completion(messages, text)

    async def aclose(self) -> None:
        self.closed = True

    def _answer(
        self,
        messages: Sequence[ChatMessage],
        max_tokens: int | None,
        temperature: float | None,
        *,
        streamed: bool,
    ) -> str:
        check_request(messages, max_tokens)
        self.calls.append(FakeCall(tuple(messages), max_tokens, temperature, streamed))
        item = self._script.pop(0) if self._script else self._default
        if isinstance(item, BaseException):
            raise item
        return item if isinstance(item, str) else item(messages)

    def _completion(self, messages: Sequence[ChatMessage], text: str) -> Completion:
        prompt_words = sum(len(m.content.split()) for m in messages)
        return Completion(
            text=text,
            model=self._model,
            usage=Usage(prompt_tokens=prompt_words, completion_tokens=len(text.split())),
            finish_reason=self._finish_reason,
            latency_ms=0.0,
        )
