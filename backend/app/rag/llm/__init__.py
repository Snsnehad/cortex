"""Language model providers (TASK-10.01): the contract, an OpenAI-compatible HTTP provider
and a scripted fake. ``create_llm`` builds the one the settings name."""

from app.config.settings import LLMSettings
from app.rag.llm.base import (
    ChatMessage,
    Completion,
    Delta,
    LLMError,
    LLMProvider,
    LLMRequestError,
    LLMUnavailableError,
    Usage,
)
from app.rag.llm.fake import FakeLLM
from app.rag.llm.openai_compatible import OpenAICompatibleLLM


def create_llm(settings: LLMSettings) -> LLMProvider:
    """Nothing connects here: the HTTP client opens connections on the first request."""
    if settings.provider == "fake":
        return FakeLLM(model=settings.model)
    return OpenAICompatibleLLM(
        base_url=settings.base_url,
        model=settings.model,
        api_key=settings.api_key.get_secret_value() if settings.api_key else None,
        timeout_seconds=settings.timeout_seconds,
        max_output_tokens=settings.max_output_tokens,
        temperature=settings.temperature,
        max_retries=settings.max_retries,
        retry_max_wait_seconds=settings.retry_max_wait_seconds,
        stream_include_usage=settings.stream_include_usage,
    )


__all__ = [
    "ChatMessage",
    "Completion",
    "Delta",
    "FakeLLM",
    "LLMError",
    "LLMProvider",
    "LLMRequestError",
    "LLMUnavailableError",
    "OpenAICompatibleLLM",
    "Usage",
    "create_llm",
]
