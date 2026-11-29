"""Hydration: from vector hits to chunks with text, checked against PostgreSQL (TASK-08.04).

The vector index holds ids only (ADR-002); the text and everything shown to a user comes
from PostgreSQL, the source of truth. Hydration is also the **last authorization check**:
a hit is kept only if, in PostgreSQL, right now,

* its chunk exists, belongs to the scope's organization and embedding profile,
* its knowledge base is one of the scope's and is not deleted (same organization),
* its document belongs to the same organization and is **READY**: a document being deleted
  (DELETING), re-processed (PENDING/PROCESSING) or FAILED is never returned, even though
  its points may still be in the index for a moment.

Nothing from the index's payload is trusted for these checks. Kept hits stay in the index's
order with its scores; a chunk hit twice is kept once (its first, best-ranked hit). One
query per call, whatever the number of hits.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Document, DocumentChunk, DocumentStatus, KnowledgeBase
from app.rag.index.vector_index import Hit
from app.rag.retrieval.scope import SearchScope


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    score: float
    document_id: uuid.UUID
    knowledge_base_id: uuid.UUID
    chunk_index: int
    text: str
    token_count: int
    page_start: int | None
    page_end: int | None
    section_path: str | None
    document_filename: str


@dataclass(frozen=True, slots=True)
class Hydrated:
    chunks: list[RetrievedChunk]
    dropped: int  # distinct hits whose chunk is gone, not READY or outside the scope


async def hydrate(session: AsyncSession, scope: SearchScope, hits: Sequence[Hit]) -> Hydrated:
    if not hits or scope.empty:
        return Hydrated(chunks=[], dropped=len(hits))
    unique: dict[uuid.UUID, Hit] = {}
    for hit in hits:
        unique.setdefault(hit.id, hit)  # first (best-ranked) hit of a chunk

    org = scope.organization_id
    rows = (
        await session.execute(
            select(DocumentChunk, Document.filename)
            .join(
                Document,
                (Document.id == DocumentChunk.document_id)
                & (Document.organization_id == DocumentChunk.organization_id),
            )
            .join(
                KnowledgeBase,
                (KnowledgeBase.id == DocumentChunk.knowledge_base_id)
                & (KnowledgeBase.organization_id == DocumentChunk.organization_id),
            )
            .where(
                DocumentChunk.id.in_(unique),
                DocumentChunk.organization_id == org,
                DocumentChunk.embedding_profile == scope.profile.name,
                DocumentChunk.knowledge_base_id.in_(scope.knowledge_base_ids),
                Document.organization_id == org,
                Document.status == DocumentStatus.READY,
                KnowledgeBase.organization_id == org,
                KnowledgeBase.deleted_at.is_(None),
            )
        )
    ).all()
    await session.commit()  # read-only (commit keeps the caller's loaded objects usable)

    found = {chunk.id: (chunk, filename) for chunk, filename in rows}
    chunks = [
        RetrievedChunk(
            chunk_id=chunk.id,
            score=hit.score,
            document_id=chunk.document_id,
            knowledge_base_id=chunk.knowledge_base_id,
            chunk_index=chunk.chunk_index,
            text=chunk.text,
            token_count=chunk.token_count,
            page_start=chunk.page_start,
            page_end=chunk.page_end,
            section_path=chunk.section_path,
            document_filename=filename,
        )
        for hit in unique.values()
        if hit.id in found
        for chunk, filename in [found[hit.id]]
    ]
    return Hydrated(chunks=chunks, dropped=len(unique) - len(chunks))
