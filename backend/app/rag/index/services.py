"""What indexing needs, built once per worker process (TASK-07.05).

Nothing is loaded or connected when this is built: the dense model and the BM25 files load
on first use, the HTTP clients connect on first request.
"""

from dataclasses import dataclass

from app.config.settings import Settings
from app.rag.chunking.tokens import ApproximateTokenCounter, TokenCounter
from app.rag.embeddings import EmbeddingProvider, create_embedding_provider
from app.rag.embeddings.local import FastEmbedProvider
from app.rag.embeddings.profiles import ProfileRegistry
from app.rag.embeddings.sparse import SparseEncoder, create_sparse_encoder
from app.rag.index.vector_index import VectorIndex


@dataclass
class IndexingServices:
    registry: ProfileRegistry
    embedder: EmbeddingProvider
    sparse: SparseEncoder
    index: VectorIndex

    @classmethod
    def create(cls, settings: Settings) -> "IndexingServices":
        return cls(
            registry=ProfileRegistry(settings),
            embedder=create_embedding_provider(settings.embeddings),
            sparse=create_sparse_encoder(settings.embeddings),
            index=VectorIndex.create(settings),
        )

    async def token_counter(self) -> tuple[TokenCounter, str]:
        """The exact counter when the model's tokenizer is available (local model), else the
        approximation (a remote API exposes no tokenizer). Returns the counter and its kind
        for the job's metrics."""
        if isinstance(self.embedder, FastEmbedProvider):
            return await self.embedder.token_counter(), "exact"
        return ApproximateTokenCounter(), "approximate"

    async def aclose(self) -> None:
        await self.embedder.aclose()
        await self.sparse.aclose()
        await self.index.aclose()
