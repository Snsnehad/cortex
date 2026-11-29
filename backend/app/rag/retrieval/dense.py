"""Dense (semantic) retrieval (TASK-08.02).

The question is embedded with the same model as the documents (``embed_query``: the
provider runs inference in a worker thread, one at a time per process) and the vector
index returns the nearest chunks **inside the search scope** (ADR-031): the scope's filter
always carries the organization and the knowledge base ids. An empty scope returns no hits
without embedding anything.

In the API process the model loads on the first search (~6 s; ~240 MiB, measured in the
backend image, TASK-08.02), not at startup: an API nobody searches stays small.
"""

import time
from dataclasses import dataclass

from app.core.errors import UpstreamUnavailableError, ValidationFailedError
from app.rag.embeddings import EmbeddingProvider, EmbeddingUnavailableError
from app.rag.index.vector_index import Hit, VectorIndex, VectorIndexUnavailableError
from app.rag.retrieval.scope import SearchScope

MAX_QUERY_CHARACTERS = 2000
MAX_TOP_K = 200


class EmbeddingServiceUnavailableError(UpstreamUnavailableError):
    default_code = "EMBEDDING_UNAVAILABLE"
    default_message = "Search is temporarily unavailable (embedding). Please retry."


class SearchIndexUnavailableError(UpstreamUnavailableError):
    default_code = "INDEX_UNAVAILABLE"
    default_message = "Search is temporarily unavailable (index). Please retry."


@dataclass(frozen=True, slots=True)
class DenseResult:
    hits: list[Hit]
    embed_ms: float
    search_ms: float


def clean_query(query: str) -> str:
    """The question as searched: trimmed, non-empty, at most MAX_QUERY_CHARACTERS."""
    cleaned = query.strip()
    if not cleaned:
        raise ValidationFailedError("The question is empty.", code="QUERY_EMPTY")
    if len(cleaned) > MAX_QUERY_CHARACTERS:
        raise ValidationFailedError(
            f"The question is longer than {MAX_QUERY_CHARACTERS} characters.",
            code="QUERY_TOO_LONG",
        )
    return cleaned


def check_top_k(top_k: int) -> int:
    if not 1 <= top_k <= MAX_TOP_K:
        raise ValidationFailedError(f"top_k must be between 1 and {MAX_TOP_K}.")
    return top_k


class DenseRetriever:
    def __init__(self, embedder: EmbeddingProvider, index: VectorIndex) -> None:
        self._embedder = embedder
        self._index = index

    async def retrieve(self, scope: SearchScope, query: str, *, top_k: int) -> DenseResult:
        question = clean_query(query)
        check_top_k(top_k)
        if scope.empty:
            return DenseResult(hits=[], embed_ms=0.0, search_ms=0.0)
        started = time.perf_counter()
        try:
            vector = await self._embedder.embed_query(question)
        except EmbeddingUnavailableError as exc:
            raise EmbeddingServiceUnavailableError from exc
        embed_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        try:
            hits = await self._index.search_dense(scope.profile, scope.tenant, vector, limit=top_k)
        except VectorIndexUnavailableError as exc:
            raise SearchIndexUnavailableError from exc
        return DenseResult(
            hits=hits, embed_ms=embed_ms, search_ms=(time.perf_counter() - started) * 1000
        )
