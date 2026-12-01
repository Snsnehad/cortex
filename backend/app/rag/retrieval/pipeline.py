"""The retrieval pipeline: every stage, configurable per request (TASK-09.03).

    scope ─▶ dense and/or keyword retrieval ─▶ fusion (RRF) ─▶ hydration (PostgreSQL)
          ─▶ optional reranking of the best candidates ─▶ min_score ─▶ final_k

``RetrievalConfig`` holds every knob; ``RetrievalConfig.from_settings`` gives the defaults
(``settings.rag``) and ``with_overrides`` applies a request's choices, checking that they
fit together. Modes:

* ``hybrid`` (default): both retrievers, fused with weighted RRF (ADR-013); the weights
  may switch one retriever off (weight 0).
* ``dense`` / ``sparse``: one retriever, its own order and scores.

Reranking reorders the first ``rerank_top_n`` candidates and keeps at most ``final_k`` of
them. It is off by default (ADR-034) and a request may switch it **on only if the server
allows it** (``rag.rerank_enabled``): loading the model takes the API close to its memory
limit (measured), so an individual request cannot make the API load it.

Each result records how it got there (``Provenance``): its rank in each retriever's list,
the fused score and the reranker's score; the final score is the last of these that
applied (reranker, else fused, else the single retriever's).

Each run completes a ``RetrievalTrace`` (stage timings and counts, see ``trace.py``) and
records it in the Prometheus metrics, failed runs included (outcome ``error``).
"""

import uuid
from dataclasses import dataclass, field, replace
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import RAGSettings
from app.core.errors import ValidationFailedError
from app.rag.embeddings import EmbeddingProvider
from app.rag.embeddings.sparse import SparseEncoder
from app.rag.index.vector_index import Hit, VectorIndex
from app.rag.retrieval.dense import DenseRetriever
from app.rag.retrieval.fusion import reciprocal_rank_fusion
from app.rag.retrieval.hydrate import RetrievedChunk, hydrate
from app.rag.retrieval.rerank import Reranker
from app.rag.retrieval.scope import SearchScope
from app.rag.retrieval.sparse import SparseRetriever
from app.rag.retrieval.trace import Outcome, RetrievalTrace

Mode = Literal["hybrid", "dense", "sparse"]
MAX_CANDIDATES = 200
MAX_FINAL_K = 50


class RerankDisabledError(ValidationFailedError):
    default_code = "RERANK_DISABLED"
    default_message = "Reranking is not enabled on this server (rag.rerank_enabled)."


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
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
    rerank_allowed: bool = field(default=False, repr=False)  # the server's rag.rerank_enabled

    @classmethod
    def from_settings(cls, rag: RAGSettings) -> "RetrievalConfig":
        return cls(
            mode="hybrid",
            top_k_dense=rag.top_k_dense,
            top_k_sparse=rag.top_k_sparse,
            fused_k=rag.fused_k,
            rerank=rag.rerank_enabled,
            rerank_top_n=rag.rerank_top_n,
            final_k=rag.final_k,
            min_score=rag.min_score,
            dense_weight=rag.dense_weight,
            sparse_weight=rag.sparse_weight,
            rrf_k=rag.rrf_k,
            rerank_allowed=rag.rerank_enabled,
        )

    def with_overrides(self, **overrides: object) -> "RetrievalConfig":
        """The request's choices (None: keep the default), checked as a whole."""
        chosen = {name: value for name, value in overrides.items() if value is not None}
        config = replace(self, **chosen)  # type: ignore[arg-type]
        config.check()
        return config

    def check(self) -> None:
        if self.rerank and not self.rerank_allowed:
            raise RerankDisabledError
        for name in ("top_k_dense", "top_k_sparse", "fused_k", "rerank_top_n", "rrf_k"):
            value = getattr(self, name)
            if not 1 <= value <= (MAX_CANDIDATES if name != "rrf_k" else 10_000):
                raise ValidationFailedError(f"{name} is out of range.")
        if not 1 <= self.final_k <= MAX_FINAL_K:
            raise ValidationFailedError(f"final_k must be between 1 and {MAX_FINAL_K}.")
        if self.dense_weight < 0 or self.sparse_weight < 0:
            raise ValidationFailedError("Weights must not be negative.")
        if self.mode == "hybrid" and self.dense_weight == 0 and self.sparse_weight == 0:
            raise ValidationFailedError("At least one retriever needs a weight above 0.")
        if self.rerank and self.final_k > self.rerank_top_n:
            raise ValidationFailedError("final_k cannot exceed rerank_top_n when reranking.")
        if self.mode == "hybrid" and self.final_k > self.fused_k:
            raise ValidationFailedError("final_k cannot exceed fused_k.")

    @property
    def uses_dense(self) -> bool:
        return self.mode == "dense" or (self.mode == "hybrid" and self.dense_weight > 0)

    @property
    def uses_sparse(self) -> bool:
        return self.mode == "sparse" or (self.mode == "hybrid" and self.sparse_weight > 0)


@dataclass(frozen=True, slots=True)
class Provenance:
    dense_rank: int | None = None
    sparse_rank: int | None = None
    fused_score: float | None = None
    rerank_score: float | None = None


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    chunks: list[RetrievedChunk]
    provenance: dict[uuid.UUID, Provenance]
    trace: RetrievalTrace  # stage timings and counts (dropped, candidates, ...)


class RetrievalPipeline:
    def __init__(
        self,
        *,
        embedder: EmbeddingProvider,
        sparse_encoder: SparseEncoder,
        index: VectorIndex,
        reranker: Reranker,
        session: AsyncSession,
    ) -> None:
        self._embedder = embedder
        self._sparse_encoder = sparse_encoder
        self._index = index
        self._reranker = reranker
        self._session = session

    async def run(
        self,
        scope: SearchScope,
        query: str,
        config: RetrievalConfig,
        trace: RetrievalTrace | None = None,
    ) -> RetrievalResult:
        """Retrieves, then completes ``trace`` (a new one if None) and records it in the
        metrics, also when a stage fails."""
        trace = trace if trace is not None else RetrievalTrace()
        try:
            result = await self._run(scope, query, config, trace)
        except BaseException:
            trace.finish(mode=config.mode, rerank=config.rerank, outcome="error")
            raise
        outcome: Outcome = "hits" if result.chunks else "no_hits"
        trace.finish(mode=config.mode, rerank=config.rerank, outcome=outcome)
        return result

    async def _run(
        self, scope: SearchScope, query: str, config: RetrievalConfig, trace: RetrievalTrace
    ) -> RetrievalResult:
        config.check()
        counts = trace.counts
        dense_hits: list[Hit] = []
        sparse_hits: list[Hit] = []
        if config.uses_dense:
            dense = await DenseRetriever(self._embedder, self._index).retrieve(
                scope, query, top_k=config.top_k_dense
            )
            dense_hits = dense.hits
            trace.add("dense_embed", dense.embed_ms)
            trace.add("dense_search", dense.search_ms)
            counts["dense_hits"] = len(dense_hits)
        if config.uses_sparse:
            sparse = await SparseRetriever(
                self._sparse_encoder, self._index, self._session
            ).retrieve(scope, query, top_k=config.top_k_sparse)
            sparse_hits = sparse.hits
            trace.add("sparse_encode", sparse.encode_ms)
            trace.add("sparse_weigh", sparse.weigh_ms)
            trace.add("sparse_search", sparse.search_ms)
            counts["sparse_hits"] = len(sparse_hits)

        provenance: dict[uuid.UUID, Provenance] = {}
        with trace.stage("fuse"):
            if config.mode == "hybrid":
                fused = reciprocal_rank_fusion(
                    {
                        "dense": (dense_hits, config.dense_weight),
                        "sparse": (sparse_hits, config.sparse_weight),
                    },
                    k=config.rrf_k,
                    limit=config.fused_k,
                )
                candidates = [f.as_hit() for f in fused]
                for f in fused:
                    provenance[f.id] = Provenance(
                        dense_rank=f.ranks.get("dense"),
                        sparse_rank=f.ranks.get("sparse"),
                        fused_score=f.score,
                    )
            else:
                candidates = dense_hits if config.mode == "dense" else sparse_hits
                key = "dense_rank" if config.mode == "dense" else "sparse_rank"
                for rank, hit in enumerate(candidates, start=1):
                    provenance.setdefault(hit.id, Provenance(**{key: rank}))
        counts["candidates"] = len(candidates)

        with trace.stage("hydrate"):
            hydrated = await hydrate(self._session, scope, candidates)
        chunks = hydrated.chunks
        counts["hydrated"] = len(chunks)
        counts["dropped"] = hydrated.dropped

        if config.rerank and chunks:
            with trace.stage("rerank"):
                chunks = await self._reranker.rerank(query.strip(), chunks[: config.rerank_top_n])
            counts["reranked"] = len(chunks)
            for chunk in chunks:
                provenance[chunk.chunk_id] = replace(
                    provenance.get(chunk.chunk_id, Provenance()), rerank_score=chunk.score
                )

        if config.min_score is not None:
            kept = [c for c in chunks if c.score >= config.min_score]
            counts["below_min_score"] = len(chunks) - len(kept)
            chunks = kept
        chunks = chunks[: config.final_k]
        counts["returned"] = len(chunks)
        return RetrievalResult(
            chunks=chunks,
            provenance={c.chunk_id: provenance.get(c.chunk_id, Provenance()) for c in chunks},
            trace=trace,
        )
