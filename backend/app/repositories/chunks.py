"""Data access for document chunks (TASK-06.06). Repositories never commit."""

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DocumentChunk
from app.rag.chunking.chunker import Chunk

INSERT_BATCH = 500  # rows per INSERT: bounds the statement's parameter memory


class ChunkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace(
        self,
        *,
        organization_id: uuid.UUID,
        knowledge_base_id: uuid.UUID,
        document_id: uuid.UUID,
        embedding_profile: str,
        chunks: Sequence[Chunk],
    ) -> None:
        """Make ``chunks`` the document's chunks for ``embedding_profile``: the old ones go,
        the new ones come, in the caller's transaction (so readers see one or the other).
        Chunks of other profiles (a reindex in progress) are left alone."""
        await self._session.execute(
            delete(DocumentChunk).where(
                DocumentChunk.document_id == document_id,
                DocumentChunk.organization_id == organization_id,
                DocumentChunk.embedding_profile == embedding_profile,
            )
        )
        for start in range(0, len(chunks), INSERT_BATCH):
            await self._session.execute(
                insert(DocumentChunk),
                [
                    {
                        "id": c.id,
                        "organization_id": organization_id,
                        "knowledge_base_id": knowledge_base_id,
                        "document_id": document_id,
                        "embedding_profile": embedding_profile,
                        "chunk_index": c.index,
                        "text": c.text,
                        "token_count": c.token_count,
                        "char_start": c.char_start,
                        "char_end": c.char_end,
                        "page_start": c.page_start,
                        "page_end": c.page_end,
                        "section_path": c.section_path,
                        "content_hash": c.content_hash,
                    }
                    for c in chunks[start : start + INSERT_BATCH]
                ],
            )
