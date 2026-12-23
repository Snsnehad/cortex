"""Request/response models for POST /api/v1/orgs/{org_id}/search (TASK-08.05, TASK-09.03)."""

import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.rag.retrieval.dense import MAX_QUERY_CHARACTERS
from app.rag.retrieval.hydrate import RetrievedChunk
from app.rag.retrieval.pipeline import (
    MAX_CANDIDATES,
    MAX_FINAL_K,
    Mode,
    Provenance,
    RetrievalConfig,
)
from app.rag.retrieval.scope import MAX_KNOWLEDGE_BASES_PER_SEARCH
from app.rag.retrieval.trace import RetrievalTrace
from app.schemas.requests import RequestModel

Candidates = Annotated[int, Field(ge=1, le=MAX_CANDIDATES)]


class SearchRequest(RequestModel):
    # Unknown fields are refused, so a misspelt knob (or 08.05's top_k) is not silently ignored.
    model_config = ConfigDict(extra="forbid")

    query: Annotated[str, Field(min_length=1, max_length=MAX_QUERY_CHARACTERS)]
    knowledge_base_ids: Annotated[
        list[uuid.UUID] | None, Field(min_length=1, max_length=MAX_KNOWLEDGE_BASES_PER_SEARCH)
    ] = Field(default=None, description="Default: every searchable knowledge base.")
    mode: Mode = Field(
        default="hybrid",
        description="hybrid (meaning and keywords, fused), dense (meaning) or sparse "
        "(keywords: codes, numbers, names).",
    )
    # Every field below defaults to the server's settings (rag.*) when omitted.
    final_k: Annotated[int, Field(ge=1, le=MAX_FINAL_K)] | None = None
    top_k_dense: Candidates | None = None
    top_k_sparse: Candidates | None = None
    fused_k: Candidates | None = None
    rerank: bool | None = Field(
        default=None,
        description="true only if the server enables reranking (rag.rerank_enabled); "
        "false switches it off for this search.",
    )
    rerank_top_n: Candidates | None = None
    min_score: float | None = None
    dense_weight: Annotated[float, Field(ge=0.0, le=100.0)] | None = None
    sparse_weight: Annotated[float, Field(ge=0.0, le=100.0)] | None = None

    def overrides(self) -> dict[str, object]:
        return self.model_dump(exclude={"query", "knowledge_base_ids"})


class ProvenanceOut(BaseModel):
    dense_rank: int | None
    sparse_rank: int | None
    fused_score: float | None
    rerank_score: float | None

    @classmethod
    def from_domain(cls, provenance: Provenance) -> "ProvenanceOut":
        return cls(
            dense_rank=provenance.dense_rank,
            sparse_rank=provenance.sparse_rank,
            fused_score=provenance.fused_score,
            rerank_score=provenance.rerank_score,
        )


class SearchHitOut(BaseModel):
    chunk_id: uuid.UUID
    score: float  # the final score: reranker, else fused, else the single retriever's
    text: str
    document_id: uuid.UUID
    document_filename: str
    knowledge_base_id: uuid.UUID
    chunk_index: int
    page_start: int | None
    page_end: int | None
    section_path: str | None
    provenance: ProvenanceOut

    @classmethod
    def from_domain(cls, chunk: RetrievedChunk, provenance: Provenance) -> "SearchHitOut":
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
            provenance=ProvenanceOut.from_domain(provenance),
        )


class SearchConfigOut(BaseModel):
    mode: Mode
    top_k_dense: int
    top_k_sparse: int
    fused_k: int
    rerank: bool
    rerank_top_n: int
    final_k: int
    min_score: float | None
    dense_weight: float
    sparse_weight: float
    rrf_k: int

    @classmethod
    def from_domain(cls, config: RetrievalConfig) -> "SearchConfigOut":
        return cls(
            mode=config.mode,
            top_k_dense=config.top_k_dense,
            top_k_sparse=config.top_k_sparse,
            fused_k=config.fused_k,
            rerank=config.rerank,
            rerank_top_n=config.rerank_top_n,
            final_k=config.final_k,
            min_score=config.min_score,
            dense_weight=config.dense_weight,
            sparse_weight=config.sparse_weight,
            rrf_k=config.rrf_k,
        )


class TraceOut(BaseModel):
    """What the search did (see app/rag/retrieval/trace.py for the stage and count names)."""

    stages_ms: dict[str, float]  # in pipeline order; stages that did not run are absent
    counts: dict[str, int]  # candidates, hydrated, dropped, returned, ...
    total_ms: float

    @classmethod
    def from_domain(cls, trace: RetrievalTrace) -> "TraceOut":
        return cls(
            stages_ms=dict(trace.stages_ms),
            counts=dict(trace.counts),
            total_ms=trace.total_ms if trace.total_ms is not None else 0.0,
        )


class SearchResponse(BaseModel):
    embedding_profile: str
    knowledge_base_ids: list[uuid.UUID]  # what was searched
    needs_reindex: list[uuid.UUID]  # left out: built with another embedding model
    config: SearchConfigOut  # the effective configuration (defaults + overrides)
    hits: list[SearchHitOut]
    trace: TraceOut
