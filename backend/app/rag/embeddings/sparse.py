"""Sparse (keyword) vectors for hybrid search (TASK-07.04).

Dense vectors find passages that *mean* the same; sparse vectors find passages that *say*
the same words (names, codes, rare terms a dense model blurs). Retrieval combines both
(Phase 8).

``Bm25Encoder`` uses fastembed's ``Qdrant/bm25``: no neural model, only a stopword list and
a stemmer (well under 1 MB on disk, ~5 MiB in memory on top of fastembed itself), and fast
(500 long texts in 0.6 s on the dev machine).

* **Documents** get BM25 term-frequency weights (saturating with ``k``, normalised by
  length). The **inverse document frequency** is not in the vectors: the collection's
  sparse vector has Qdrant's ``idf`` modifier, which computes it from the live index.
* **Queries** get weight 1 per distinct term.
* Term ids are hashes of the stemmed words, so the same word always has the same id.
* Text made only of stopwords gives an **empty** vector; the index stores no sparse vector
  for it and a sparse search for it returns nothing.
"""

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import anyio
import httpx
from anyio import to_thread

from app.config.settings import EmbeddingSettings
from app.core.logging import get_logger
from app.rag.embeddings.base import (
    EmbeddingRequestError,
    EmbeddingUnavailableError,
    SparseVector,
)

if TYPE_CHECKING:
    from fastembed import SparseTextEmbedding

logger = get_logger("cortex.embeddings")


@runtime_checkable
class SparseEncoder(Protocol):
    async def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        """One sparse vector per text, in order (possibly empty)."""
        ...

    async def encode_query(self, text: str) -> SparseVector: ...

    async def aclose(self) -> None: ...


def _to_sparse(indices: Any, values: Any) -> SparseVector:
    pairs = sorted(zip((int(i) for i in indices), (float(v) for v in values), strict=True))
    if len({i for i, _ in pairs}) != len(pairs):
        raise EmbeddingRequestError("The sparse encoder returned a repeated term id.")
    return SparseVector(tuple(i for i, _ in pairs), tuple(v for _, v in pairs))


class Bm25Encoder:
    def __init__(self, model: str, *, cache_dir: str, language: str = "english") -> None:
        self._model_name = model
        self._cache_dir = cache_dir
        self._language = language
        self._model: SparseTextEmbedding | None = None
        self._lock = anyio.Lock()

    async def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        if not texts:
            return []
        async with self._lock:
            model = await self._loaded()
            vectors = await to_thread.run_sync(self._passages, model, list(texts))
        if len(vectors) != len(texts):
            raise EmbeddingRequestError(
                f"The sparse encoder returned {len(vectors)} vectors for {len(texts)} texts."
            )
        return vectors

    async def encode_query(self, text: str) -> SparseVector:
        async with self._lock:
            model = await self._loaded()
            return await to_thread.run_sync(self._query, model, text)

    async def aclose(self) -> None:
        self._model = None

    async def _loaded(self) -> "SparseTextEmbedding":
        if self._model is None:
            self._model = await to_thread.run_sync(self._load)
        return self._model

    def _load(self) -> "SparseTextEmbedding":
        from fastembed import SparseTextEmbedding  # only where vectors are made

        try:
            model = SparseTextEmbedding(
                self._model_name, cache_dir=self._cache_dir, language=self._language
            )
        except ValueError as exc:  # unknown model or language
            raise EmbeddingRequestError(
                f"The sparse model {self._model_name!r} ({self._language}) is not available."
            ) from exc
        except (OSError, httpx.HTTPError, RuntimeError) as exc:
            raise EmbeddingUnavailableError("The sparse model could not be loaded.") from exc
        logger.info("embeddings.sparse_model_loaded", model=self._model_name)
        return model

    @staticmethod
    def _passages(model: "SparseTextEmbedding", texts: list[str]) -> list[SparseVector]:
        return [_to_sparse(e.indices, e.values) for e in model.passage_embed(texts)]

    @staticmethod
    def _query(model: "SparseTextEmbedding", text: str) -> SparseVector:
        [embedding] = list(model.query_embed(text))
        return _to_sparse(embedding.indices, embedding.values)


_WORD = re.compile(r"\w+")
_FAKE_STOPWORDS = frozenset({"a", "an", "and", "of", "the", "to"})


class FakeSparseEncoder:
    """Deterministic stand-in for tests: lowercase words (a few stopwords dropped), hashed
    to ids; documents weigh by count, queries 1 per distinct word."""

    async def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        return [self.vector(text, query=False) for text in texts]

    async def encode_query(self, text: str) -> SparseVector:
        return self.vector(text, query=True)

    async def aclose(self) -> None:
        return None

    @staticmethod
    def vector(text: str, *, query: bool) -> SparseVector:
        counts = Counter(
            int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")
            for word in _WORD.findall(text.lower())
            if word not in _FAKE_STOPWORDS
        )
        return _to_sparse(counts.keys(), [1.0 if query else float(c) for c in counts.values()])


def create_sparse_encoder(settings: EmbeddingSettings) -> SparseEncoder:
    return Bm25Encoder(
        settings.sparse_model, cache_dir=settings.cache_dir, language=settings.sparse_language
    )
