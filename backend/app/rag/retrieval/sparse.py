"""Sparse (keyword) retrieval with BM25 (TASK-08.03).

Finds chunks that contain the question's words: product codes, ticket numbers, names and
rare terms that dense retrieval blurs (two error codes that differ in one digit look alike
to an embedding model, but are different words to BM25). Words are stemmed and stopwords
dropped by the BM25 encoder; Qdrant weighs each word by its rarity in the live index (IDF).

Same rules as dense retrieval: the scope's filter (organization and knowledge bases) on
every search, an empty scope returns no hits, the question is trimmed and checked. A
question of stopwords only ("what is the") has no keywords: no keyword hits, not an error.

In the API process the BM25 files load on the first search (< 1 MB, ~5 MiB; ADR-028).
"""

import time
from dataclasses import dataclass

from app.rag.embeddings import EmbeddingUnavailableError
from app.rag.embeddings.sparse import SparseEncoder
from app.rag.index.vector_index import Hit, VectorIndex, VectorIndexUnavailableError
from app.rag.retrieval.dense import (
    EmbeddingServiceUnavailableError,
    SearchIndexUnavailableError,
    check_top_k,
    clean_query,
)
from app.rag.retrieval.scope import SearchScope


@dataclass(frozen=True, slots=True)
class SparseResult:
    hits: list[Hit]
    encode_ms: float
    search_ms: float
    terms: int  # distinct keywords searched for (0: nothing to search)


class SparseRetriever:
    def __init__(self, encoder: SparseEncoder, index: VectorIndex) -> None:
        self._encoder = encoder
        self._index = index

    async def retrieve(self, scope: SearchScope, query: str, *, top_k: int) -> SparseResult:
        question = clean_query(query)
        check_top_k(top_k)
        if scope.empty:
            return SparseResult(hits=[], encode_ms=0.0, search_ms=0.0, terms=0)
        started = time.perf_counter()
        try:
            vector = await self._encoder.encode_query(question)
        except EmbeddingUnavailableError as exc:
            raise EmbeddingServiceUnavailableError from exc
        encode_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()  # stopwords only: the index answers [] without a request
        try:
            hits = await self._index.search_sparse(scope.profile, scope.tenant, vector, limit=top_k)
        except VectorIndexUnavailableError as exc:
            raise SearchIndexUnavailableError from exc
        return SparseResult(
            hits=hits,
            encode_ms=encode_ms,
            search_ms=(time.perf_counter() - started) * 1000,
            terms=len(vector.indices),
        )
