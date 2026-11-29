"""Request/response models for POST /api/v1/orgs/{org_id}/search (TASK-08.05)."""

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.rag.retrieval.dense import MAX_QUERY_CHARACTERS
from app.rag.retrieval.hydrate import Hydrated, RetrievedChunk
from app.rag.retrieval.scope import MAX_KNOWLEDGE_BASES_PER_SEARCH

MAX_API_TOP_K = 50

SearchMode = Literal["dense", "sparse", "both"]


class SearchRequest(BaseModel):
    query: Annotated[str, Field(min_length=1, max_length=MAX_QUERY_CHARACTERS)]
    knowledge_base_ids: Annotated[
        list[uuid.UUID] | None, Field(min_length=1, max_length=MAX_KNOWLEDGE_BASES_PER_SEARCH)
    ] = Field(default=None, description="Default: every searchable knowledge base.")
    mode: SearchMode = Field(
        default="both",
        description="dense (meaning), sparse (keywords: codes, numbers, names) or both, "
        "returned as two separate lists (combining them comes with hybrid search).",
    )
    top_k: Annotated[int, Field(ge=1, le=MAX_API_TOP_K)] = 10


class SearchHitOut(BaseModel):
    chunk_id: uuid.UUID
    score: float
    text: str
    document_id: uuid.UUID
    document_filename: str
    knowledge_base_id: uuid.UUID
    chunk_index: int
    page_start: int | None
    page_end: int | None
    section_path: str | None

    @classmethod
    def from_domain(cls, chunk: RetrievedChunk) -> "SearchHitOut":
        return cls(
            chunk_id=chunk.chunk_id,
            score=chunk.score,
            text=chunk.text,
            document_id=chunk.document_id,
            document_filename=chunk.document_filename,
            knowledge_base_id=chunk.knowledge_base_id,
            chunk_index=chunk.chunk_index,
            page_start=chunk.page_start,
            page_end=chunk.page_end,
            section_path=chunk.section_path,
        )


class SearchResultsOut(BaseModel):
    hits: list[SearchHitOut]
    # Hits the index returned that PostgreSQL refused (document not READY, gone, ...).
    dropped: int

    @classmethod
    def from_domain(cls, hydrated: Hydrated) -> "SearchResultsOut":
        return cls(
            hits=[SearchHitOut.from_domain(c) for c in hydrated.chunks], dropped=hydrated.dropped
        )


class SearchResponse(BaseModel):
    mode: SearchMode
    embedding_profile: str
    knowledge_base_ids: list[uuid.UUID]  # what was searched
    needs_reindex: list[uuid.UUID]  # left out: built with another embedding model
    dense: SearchResultsOut | None
    sparse: SearchResultsOut | None
    # scope, dense_embed, dense_search, sparse_encode, sparse_weigh, sparse_search, hydrate,
    # total
    timings_ms: dict[str, float]
