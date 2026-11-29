"""Keyword weights from the searched corpus only (TASK-08.06, ADR-033).

BM25 weighs a query word by its rarity, the inverse document frequency:

    idf(t) = ln((N - df(t) + 0.5) / (df(t) + 0.5) + 1)

with N the number of chunks searched and df(t) how many of them contain t (the formula
Qdrant's ``idf`` modifier and the BM25 literature use). Qdrant would compute it over the
whole collection, i.e. over **every organization's** chunks, so one organization's
documents would change another's ranking and scores (a cross-tenant side channel, found in
TASK-08.05). Here it is computed from PostgreSQL over exactly the search scope: chunks of
READY documents in the scope's knowledge bases, of the scope's organization and profile.
Nothing outside the scope takes part.

The statistics are derived at query time from each chunk's ``sparse_term_ids``, not kept in
counters, so they can never drift from the data. One query scans the scope's chunks once
(fast at this project's scale; cache N and df per knowledge base if tenants grow large).
"""

import math
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Document, DocumentChunk, DocumentStatus
from app.rag.retrieval.scope import SearchScope


def bm25_idf(chunks: int, containing: int) -> float:
    return math.log((chunks - containing + 0.5) / (containing + 0.5) + 1.0)


async def scope_idf(
    session: AsyncSession, scope: SearchScope, term_ids: Sequence[int]
) -> dict[int, float]:
    """IDF of each term over the scope's searchable chunks. Terms no chunk contains are
    left out (they cannot match anything)."""
    terms = list(dict.fromkeys(term_ids))
    if scope.empty or not terms:
        return {}
    has_term = [
        func.count().filter(DocumentChunk.sparse_term_ids.contains([term])) for term in terms
    ]
    row = (
        await session.execute(
            select(func.count(), *has_term)
            .select_from(DocumentChunk)
            .join(
                Document,
                (Document.id == DocumentChunk.document_id)
                & (Document.organization_id == DocumentChunk.organization_id),
            )
            .where(
                DocumentChunk.organization_id == scope.organization_id,
                DocumentChunk.knowledge_base_id.in_(scope.knowledge_base_ids),
                DocumentChunk.embedding_profile == scope.profile.name,
                DocumentChunk.sparse_term_ids.is_not(None),
                Document.status == DocumentStatus.READY,
            )
        )
    ).one()
    await session.commit()  # read-only (commit keeps the caller's loaded objects usable)
    chunks, counts = int(row[0]), [int(c) for c in row[1:]]
    return {
        term: bm25_idf(chunks, containing)
        for term, containing in zip(terms, counts, strict=True)
        if containing > 0
    }
