"""Local embeddings with fastembed: an ONNX model on the CPU, no external service
(TASK-07.01).

* The model is loaded on first use, not at import or construction: the API process and a
  worker that never embeds pay nothing. Loading downloads the files into
  ``embeddings.cache_dir`` once (67 MB for bge-small).
* Inference runs in a worker thread (it is CPU-bound) and one call at a time per process.
* The ONNX memory arena is off by default (``embeddings.onnx_memory_arena``): measured on
  bge-small with ~440-token chunks, peak memory per process stayed at ~205 MiB for any
  batch size instead of 310-760 MiB, for 15-20 % less speed.
* Documents and queries go through fastembed's ``passage_embed`` / ``query_embed``, so
  any model-specific prefix is applied by fastembed.
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import anyio
import httpx
from anyio import to_thread

from app.core.logging import get_logger
from app.rag.chunking.tokens import TokenizerCounter
from app.rag.embeddings.base import (
    EmbeddingRequestError,
    EmbeddingUnavailableError,
    Vector,
    check_vectors,
)

if TYPE_CHECKING:
    from fastembed import TextEmbedding

logger = get_logger("cortex.embeddings")


class FastEmbedProvider:
    def __init__(
        self,
        model: str,
        dimensions: int,
        *,
        cache_dir: str,
        threads: int = 1,
        batch_size: int = 32,
        memory_arena: bool = False,
    ) -> None:
        self._model_name = model
        self._dimensions = dimensions
        self._cache_dir = cache_dir
        self._threads = threads
        self._batch_size = batch_size
        self._memory_arena = memory_arena
        self._model: TextEmbedding | None = None
        self._lock = anyio.Lock()

    @property
    def model(self) -> str:
        return self._model_name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        if not texts:
            return []
        async with self._lock:
            model = await self._loaded()
            vectors = await to_thread.run_sync(self._passages, model, list(texts))
        return check_vectors(vectors, len(texts), self._dimensions)

    async def embed_query(self, text: str) -> Vector:
        async with self._lock:
            model = await self._loaded()
            vectors = await to_thread.run_sync(self._queries, model, text)
        return check_vectors(vectors, 1, self._dimensions)[0]

    async def token_counter(self) -> TokenizerCounter:
        """Exact token counts with this model's own tokenizer (for chunk sizes)."""
        async with self._lock:
            model = await self._loaded()
        tokenizer = getattr(getattr(model, "model", None), "tokenizer", None)
        if tokenizer is None:
            raise EmbeddingRequestError("This embedding model exposes no tokenizer.")
        return TokenizerCounter(tokenizer)

    async def aclose(self) -> None:
        self._model = None

    async def _loaded(self) -> "TextEmbedding":
        if self._model is None:
            self._model = await to_thread.run_sync(self._load)
        return self._model

    def _load(self) -> "TextEmbedding":
        from fastembed import TextEmbedding  # heavy import (onnxruntime): only when used

        try:
            model = TextEmbedding(
                self._model_name,
                cache_dir=self._cache_dir,
                threads=self._threads,
                enable_cpu_mem_arena=self._memory_arena,
            )
        except ValueError as exc:  # fastembed: a model it does not support
            raise EmbeddingRequestError(
                f"The embedding model {self._model_name!r} is not available in fastembed."
            ) from exc
        except (OSError, httpx.HTTPError, RuntimeError) as exc:  # download / file problems
            raise EmbeddingUnavailableError(
                "The embedding model could not be loaded (download or files)."
            ) from exc
        logger.info("embeddings.model_loaded", model=self._model_name, threads=self._threads)
        return model

    def _passages(self, model: "TextEmbedding", texts: list[str]) -> list[Any]:
        return [v.tolist() for v in model.passage_embed(texts, batch_size=self._batch_size)]

    def _queries(self, model: "TextEmbedding", text: str) -> list[Any]:
        return [v.tolist() for v in model.query_embed(text)]
