"""Reranking: a cross-encoder reads the question and each candidate passage together
(TASK-09.02, ADR-034).

Retrieval scores the question and the passages separately (an embedding each, or word
overlap); a cross-encoder scores each (question, passage) pair jointly, which judges
relevance better: a passage that repeats the question's words but answers something else
ranks low, a passage that answers in other words ranks high. It is slower, so it only
re-orders the few best candidates.

* ``CrossEncoderReranker``: fastembed's ``TextCrossEncoder`` (``rag.reranker_model``,
  ms-marco-MiniLM-L-6-v2, 80 MB), loaded on first use, inference in a worker thread,
  batches of 4, the ONNX memory arena off. Each passage is cut to ``rag.rerank_max_words``
  words first: the cost grows with the square of the length (measured: 10 passages of
  ~250 tokens ≈ 1 s with 2 threads; full 512-token chunks ≈ 3 s).
* ``NoOpReranker``: keeps the order and the scores.

**Off by default** (``rag.rerank_enabled``, owner's decision): +~120 MiB in the API and
about a second per search, to be switched on once the retrieval evaluation (Phase 14) shows
it improves answers. The scores are the model's raw relevance logits (higher is more
relevant; they are not probabilities and not comparable with retrieval scores).
"""

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import anyio
import httpx
from anyio import to_thread

from app.config.settings import Settings
from app.core.logging import get_logger
from app.rag.embeddings.base import EmbeddingRequestError, EmbeddingUnavailableError
from app.rag.retrieval.hydrate import RetrievedChunk

if TYPE_CHECKING:
    from fastembed.rerank.cross_encoder import TextCrossEncoder

logger = get_logger("cortex.rerank")

RERANK_BATCH = 4  # pairs per inference call (memory: attention grows with batch x length^2)


@runtime_checkable
class Reranker(Protocol):
    async def rerank(self, question: str, chunks: Sequence[RetrievedChunk]) -> list[RetrievedChunk]:
        """The chunks, best first, with the reranker's scores."""
        ...

    async def aclose(self) -> None: ...


class NoOpReranker:
    async def rerank(self, question: str, chunks: Sequence[RetrievedChunk]) -> list[RetrievedChunk]:
        return list(chunks)

    async def aclose(self) -> None:
        return None


def cut_to_words(text: str, max_words: int) -> str:
    words = text.split()
    return text if len(words) <= max_words else " ".join(words[:max_words])


class CrossEncoderReranker:
    def __init__(
        self, model: str, *, cache_dir: str, threads: int = 2, max_words: int = 200
    ) -> None:
        self._model_name = model
        self._cache_dir = cache_dir
        self._threads = threads
        self._max_words = max_words
        self._model: TextCrossEncoder | None = None
        self._lock = anyio.Lock()

    async def rerank(self, question: str, chunks: Sequence[RetrievedChunk]) -> list[RetrievedChunk]:
        if not chunks:
            return []
        passages = [cut_to_words(c.text, self._max_words) for c in chunks]
        async with self._lock:
            model = await self._loaded()
            scores = await to_thread.run_sync(self._score, model, question, passages)
        if len(scores) != len(chunks):
            raise EmbeddingRequestError(
                f"The reranker returned {len(scores)} scores for {len(chunks)} passages."
            )
        # Best first; equal scores keep their previous order (sorted() is stable).
        ranked = sorted(zip(chunks, scores, strict=True), key=lambda pair: -pair[1])
        return [replace(chunk, score=score) for chunk, score in ranked]

    async def aclose(self) -> None:
        self._model = None

    async def _loaded(self) -> "TextCrossEncoder":
        if self._model is None:
            self._model = await to_thread.run_sync(self._load)
        return self._model

    def _load(self) -> "TextCrossEncoder":
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        try:
            model = TextCrossEncoder(
                self._model_name,
                cache_dir=self._cache_dir,
                threads=self._threads,
                enable_cpu_mem_arena=False,
            )
        except ValueError as exc:
            raise EmbeddingRequestError(
                f"The reranker model {self._model_name!r} is not available in fastembed."
            ) from exc
        except (OSError, httpx.HTTPError, RuntimeError) as exc:
            raise EmbeddingUnavailableError("The reranker model could not be loaded.") from exc
        logger.info("rerank.model_loaded", model=self._model_name, threads=self._threads)
        return model

    @staticmethod
    def _score(model: "TextCrossEncoder", question: str, passages: list[str]) -> list[float]:
        return [float(s) for s in model.rerank(question, passages, batch_size=RERANK_BATCH)]


def create_reranker(settings: Settings) -> Reranker:
    """The cross-encoder (nothing loads until it is used); whether to use it per search is
    the retrieval pipeline's decision (``rag.rerank_enabled`` or a request override)."""
    rag = settings.rag
    return CrossEncoderReranker(
        rag.reranker_model,
        cache_dir=settings.embeddings.cache_dir,
        threads=rag.rerank_threads,
        max_words=rag.rerank_max_words,
    )


__all__ = [
    "CrossEncoderReranker",
    "NoOpReranker",
    "Reranker",
    "create_reranker",
    "cut_to_words",
]
