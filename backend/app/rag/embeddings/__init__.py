"""Dense and sparse embedding providers and embedding profiles."""

from app.config.settings import EmbeddingSettings
from app.rag.embeddings.base import (
    EmbeddingError,
    EmbeddingProvider,
    EmbeddingRequestError,
    EmbeddingUnavailableError,
    Vector,
)
from app.rag.embeddings.fake import FakeEmbedder

__all__ = [
    "EmbeddingError",
    "EmbeddingProvider",
    "EmbeddingRequestError",
    "EmbeddingUnavailableError",
    "FakeEmbedder",
    "Vector",
    "create_embedding_provider",
]


def create_embedding_provider(settings: EmbeddingSettings) -> EmbeddingProvider:
    """The provider the settings ask for. Nothing is loaded or connected until first use."""
    if settings.provider == "openai_compatible":
        from app.rag.embeddings.openai_compatible import OpenAICompatibleProvider

        if not settings.base_url:
            raise ValueError("embeddings.base_url is required for the openai_compatible provider")
        return OpenAICompatibleProvider(
            base_url=settings.base_url,
            model=settings.model,
            dimensions=settings.dimensions,
            api_key=settings.api_key.get_secret_value() if settings.api_key else None,
            batch_size=settings.batch_size,
            timeout_seconds=settings.timeout_seconds,
            max_retries=settings.max_retries,
            retry_max_wait_seconds=settings.retry_max_wait_seconds,
        )
    from app.rag.embeddings.local import FastEmbedProvider

    return FastEmbedProvider(
        settings.model,
        settings.dimensions,
        cache_dir=settings.cache_dir,
        threads=settings.threads,
        batch_size=settings.local_batch_size,
        memory_arena=settings.onnx_memory_arena,
    )
