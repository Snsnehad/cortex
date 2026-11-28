"""BM25 vectors in the real Qdrant: keyword search ranks with Qdrant's IDF (TASK-07.04)."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.rag.embeddings.sparse import Bm25Encoder
from app.rag.index.vector_index import IndexedChunk, TenantScope, VectorIndex

pytestmark = pytest.mark.anyio

MODEL_CACHE = str(Path(__file__).resolve().parents[3] / "model_cache")


@pytest.fixture
async def index() -> AsyncIterator[VectorIndex]:
    base = Settings()
    prefix = f"test_{uuid.uuid4().hex[:10]}_"
    settings = base.model_copy(
        update={"qdrant": base.qdrant.model_copy(update={"collection_prefix": prefix})}
    )
    index = VectorIndex.create(settings)
    try:
        yield index
    finally:
        await index.aclose()
        async with httpx.AsyncClient(base_url=settings.qdrant.url, timeout=10) as client:
            for c in (await client.get("/collections")).json()["result"]["collections"]:
                if c["name"].startswith(prefix):
                    await client.delete(f"/collections/{c['name']}")


async def test_keyword_search_ranks_by_bm25_with_idf(index: VectorIndex) -> None:
    encoder = Bm25Encoder("Qdrant/bm25", cache_dir=MODEL_CACHE)
    texts = [
        "The travel policy covers flights and hotels.",
        "Vacation requests need manager approval; vacation days roll over.",
        "Payroll runs monthly. The policy is reviewed yearly.",
        "Security badges must be worn at all times.",
    ]
    org, kb, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sparse = await encoder.encode_documents(texts)
    profile = index._registry.active
    await index.upsert(
        profile,
        [
            IndexedChunk(
                id=uuid.uuid5(doc, str(i)),
                organization_id=org,
                knowledge_base_id=kb,
                document_id=doc,
                chunk_index=i,
                dense=[1.0] + [0.0] * (profile.dimensions - 1),
                sparse=vector,
            )
            for i, vector in enumerate(sparse)
        ],
    )

    hits = await index.search_sparse(
        profile, TenantScope(org), await encoder.encode_query("vacation policy"), limit=4
    )

    # "vacation" is rarer than "policy" (1 chunk vs 2): IDF makes it count more, so the
    # vacation chunk is first; the two "policy" chunks follow in either order (length
    # normalisation decides); the badge chunk has neither word and is not found.
    assert hits[0].chunk_index == 1
    assert sorted(h.chunk_index for h in hits[1:]) == [0, 2]
    assert hits[0].score > max(h.score for h in hits[1:])
