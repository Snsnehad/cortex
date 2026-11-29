"""BM25 vectors in the real Qdrant (TASK-07.04; weighting changed in TASK-08.06).

The collection's sparse vector has no Qdrant modifier (ADR-033): a score is the sum, over
the words a chunk shares with the question, of the question's weight for the word times the
chunk's BM25 weight. The question's weights are the per-scope IDF
(``app/rag/retrieval/term_stats.py``); here they are set by hand to show the arithmetic.
"""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.rag.embeddings.base import SparseVector
from app.rag.embeddings.sparse import Bm25Encoder
from app.rag.index.vector_index import IndexedChunk, TenantScope, VectorIndex

pytestmark = pytest.mark.anyio

MODEL_CACHE = str(Path(__file__).resolve().parents[3] / "model_cache")
TEXTS = [
    "The travel policy covers flights and hotels.",
    "Vacation requests need manager approval; vacation days roll over.",
    "Payroll runs monthly. The policy is reviewed yearly.",
    "Security badges must be worn at all times.",
]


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


async def test_scores_are_query_weight_times_document_weight(index: VectorIndex) -> None:
    encoder = Bm25Encoder("Qdrant/bm25", cache_dir=MODEL_CACHE)
    org, kb, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    documents = await encoder.encode_documents(TEXTS)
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
            for i, vector in enumerate(documents)
        ],
    )
    # One word at a time: a vector's term ids are sorted by id, not in word order.
    [vacation] = (await encoder.encode_query("vacation")).indices
    [policy] = (await encoder.encode_query("policy")).indices
    weight = {i: dict(zip(v.indices, v.values, strict=True)) for i, v in enumerate(documents)}

    async def ranking(w_vacation: float, w_policy: float) -> list[tuple[int, float]]:
        query = SparseVector(
            *zip(*sorted({vacation: w_vacation, policy: w_policy}.items()), strict=True)
        )
        hits = await index.search_sparse(profile, TenantScope(org), query, limit=4)
        return [(h.chunk_index, h.score) for h in hits]

    # "policy" weighted up: the two policy chunks lead; "vacation" up: its chunk leads.
    by_policy = await ranking(0.1, 3.0)
    by_vacation = await ranking(3.0, 0.1)

    assert {i for i, _ in by_policy[:2]} == {0, 2}
    assert by_vacation[0][0] == 1
    # The arithmetic, exactly: Σ query weight x document weight over shared words.
    for chunk, score in by_vacation:
        expected = 3.0 * weight[chunk].get(vacation, 0.0) + 0.1 * weight[chunk].get(policy, 0.0)
        assert score == pytest.approx(expected, rel=1e-5)
    assert 3 not in {i for i, _ in by_vacation}  # the badge chunk shares no word
