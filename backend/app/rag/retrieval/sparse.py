"""Sparse (keyword) retrieval with BM25 (TASK-08.03).

Finds chunks that contain the question's words: product codes, ticket numbers, names and
rare terms that dense retrieval blurs (two error codes that differ in one digit look alike
to an embedding model, but are different words to BM25). Words are stemmed and stopwords
dropped by the BM25 encoder. Each word is weighted by its rarity (IDF) **within the search
scope**, computed from PostgreSQL (TASK-08.06, ADR-033), so no other organization's
documents affect the ranking or the scores; the documents carry BM25 term weights, and a
score is the sum of IDF x term weight over the words they share with the question.

Same rules as dense retrieval: the scope's filter (organization and knowledge bases) on
every search, an empty scope returns no hits, the question is trimmed and checked. A
question with no words that occur in the scope ("what is the", or words no document uses)
has nothing to search: no keyword hits, not an error.

In the API process the BM25 files load on the first search (< 1 MB, ~5 MiB; ADR-028).
"""

import time
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.rag.embeddings import EmbeddingUnavailableError
from app.rag.embeddings.base import SparseVector
from app.rag.embeddings.sparse import SparseEncoder
from app.rag.index.vector_index import Hit, VectorIndex, VectorIndexUnavailableError
from app.rag.retrieval.dense import (
    EmbeddingServiceUnavailableError,
    SearchIndexUnavailableError,
    check_top_k,
    clean_query,
)
from app.rag.retrieval.scope import SearchScope
from app.rag.retrieval.term_stats import scope_idf


@dataclass(frozen=True, slots=True)
class SparseResult:
    hits: list[Hit]
    encode_ms: float
    weigh_ms: float  # per-scope IDF from PostgreSQL (ADR-033)
    search_ms: float
    terms: int  # distinct keywords searched for that occur in the scope (0: nothing to search)


class SparseRetriever:
    def __init__(self, encoder: SparseEncoder, index: VectorIndex, session: AsyncSession) -> None:
        self._encoder = encoder
        self._index = index
        self._session = session

    async def retrieve(self, scope: SearchScope, query: str, *, top_k: int) -> SparseResult:
        question = clean_query(query)
        check_top_k(top_k)
        if scope.empty:
            return SparseResult(hits=[], encode_ms=0.0, weigh_ms=0.0, search_ms=0.0, terms=0)
        started = time.perf_counter()
        try:
            vector = await self._encoder.encode_query(question)
        except EmbeddingUnavailableError as exc:
            raise EmbeddingServiceUnavailableError from exc
        encode_ms = (time.perf_counter() - started) * 1000

        # Each word weighs its rarity in the scope, never across organizations (ADR-033).
        started = time.perf_counter()
        idf = await scope_idf(self._session, scope, vector.indices)
        kept = [term for term in vector.indices if term in idf]
        weighted = SparseVector(tuple(kept), tuple(idf[term] for term in kept))
        weigh_ms = (time.perf_counter() - started) * 1000

        started = time.perf_counter()  # no known words: the index answers [] without a request
        try:
            hits = await self._index.search_sparse(
                scope.profile, scope.tenant, weighted, limit=top_k
            )
        except VectorIndexUnavailableError as exc:
            raise SearchIndexUnavailableError from exc
        return SparseResult(
            hits=hits,
            encode_ms=encode_ms,
            weigh_ms=weigh_ms,
            search_ms=(time.perf_counter() - started) * 1000,
            terms=len(kept),
        )
