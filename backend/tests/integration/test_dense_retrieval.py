"""Dense retrieval with the real model and the real Qdrant (TASK-08.02): known questions
find the expected passage in the top 5, and never anything outside the search scope."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.core.errors import ValidationFailedError
from app.rag.embeddings import EmbeddingUnavailableError
from app.rag.embeddings.local import FastEmbedProvider
from app.rag.embeddings.profiles import ProfileRegistry
from app.rag.index.vector_index import IndexedChunk, VectorIndex
from app.rag.retrieval.dense import (
    MAX_QUERY_CHARACTERS,
    DenseRetriever,
    EmbeddingServiceUnavailableError,
    SearchIndexUnavailableError,
)
from app.rag.retrieval.scope import SearchScope
from tests.integration.conftest import drop_collections

pytestmark = pytest.mark.anyio

MODEL_CACHE = str(Path(__file__).resolve().parents[3] / "model_cache")

CORPUS = {
    "vacation": "Full-time employees receive twenty-five days of paid vacation per calendar year.",
    "payroll": "Salaries are paid monthly, on the last working day of each month.",
    "travel": "Hotel and flight costs on business trips are reimbursed with receipts.",
    "badges": "Security badges must be worn visibly at all times inside the building.",
    "remote": "Staff may work from home up to three days a week with manager approval.",
    "parental": "New parents are entitled to sixteen weeks of paid parental leave.",
    "training": "Each employee has an annual training budget of 1,500 euros for courses.",
    "hiring": "Every job opening is posted internally for one week before external hiring.",
}

QUESTIONS = [
    ("How many days off do I get each year?", "vacation"),
    ("When do we get our pay?", "payroll"),
    ("Can I claim my hotel bill after a business trip?", "travel"),
    ("Do I have to wear my ID card in the office?", "badges"),
    ("Is working from home allowed?", "remote"),
    ("How long is maternity or paternity leave?", "parental"),
    ("Is there money for professional courses?", "training"),
]


@pytest.fixture(scope="module")
def embedder() -> FastEmbedProvider:
    return FastEmbedProvider("BAAI/bge-small-en-v1.5", 384, cache_dir=MODEL_CACHE, batch_size=4)


@pytest.fixture
async def index(test_settings: Settings) -> AsyncIterator[VectorIndex]:
    index = VectorIndex.create(test_settings)
    try:
        yield index
    finally:
        await index.aclose()
        await drop_collections(test_settings)


@pytest.fixture
def registry(test_settings: Settings) -> ProfileRegistry:
    return ProfileRegistry(test_settings)


async def index_corpus(
    embedder: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
    organization_id: uuid.UUID,
    knowledge_base_id: uuid.UUID,
    corpus: dict[str, str] = CORPUS,
) -> dict[uuid.UUID, str]:
    """Index each passage as chunk 0 of its own document; returns document id → topic."""
    names = list(corpus)
    vectors = await embedder.embed_documents([corpus[n] for n in names])
    documents = {uuid.uuid4(): name for name in names}
    await index.upsert(
        registry.active,
        [
            IndexedChunk(
                id=uuid.uuid5(document_id, "0"),
                organization_id=organization_id,
                knowledge_base_id=knowledge_base_id,
                document_id=document_id,
                chunk_index=0,
                dense=vector,
            )
            for (document_id, _), vector in zip(documents.items(), vectors, strict=True)
        ],
    )
    return documents


def scope_of(registry: ProfileRegistry, org: uuid.UUID, *kbs: uuid.UUID) -> SearchScope:
    return SearchScope(organization_id=org, profile=registry.active, knowledge_base_ids=kbs)


# --- finding the right passage --------------------------------------------------------------


@pytest.mark.parametrize(("question", "topic"), QUESTIONS)
async def test_a_known_question_finds_its_passage_in_the_top_5(
    embedder: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
    question: str,
    topic: str,
) -> None:
    org, kb = uuid.uuid4(), uuid.uuid4()
    documents = await index_corpus(embedder, index, registry, org, kb)

    result = await DenseRetriever(embedder, index).retrieve(
        scope_of(registry, org, kb), question, top_k=5
    )

    found = [documents[hit.document_id] for hit in result.hits]
    assert topic in found
    assert found[0] == topic  # in practice the best match, not just somewhere in the top 5
    assert [h.score for h in result.hits] == sorted((h.score for h in result.hits), reverse=True)
    assert result.embed_ms >= 0
    assert result.search_ms >= 0


async def test_top_k_limits_the_number_of_hits(
    embedder: FastEmbedProvider, index: VectorIndex, registry: ProfileRegistry
) -> None:
    org, kb = uuid.uuid4(), uuid.uuid4()
    await index_corpus(embedder, index, registry, org, kb)
    retriever = DenseRetriever(embedder, index)

    assert len((await retriever.retrieve(scope_of(registry, org, kb), "pay", top_k=3)).hits) == 3
    assert len((await retriever.retrieve(scope_of(registry, org, kb), "pay", top_k=50)).hits) == 8


# --- never outside the scope ----------------------------------------------------------------


async def test_another_organizations_passages_are_never_returned(
    embedder: FastEmbedProvider, index: VectorIndex, registry: ProfileRegistry
) -> None:
    mine, theirs, kb = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await index_corpus(embedder, index, registry, mine, kb, {"payroll": CORPUS["payroll"]})
    # The exact answer, word for word, but in another organization (even the same KB id).
    await index_corpus(embedder, index, registry, theirs, kb, {"vacation": CORPUS["vacation"]})

    result = await DenseRetriever(embedder, index).retrieve(
        scope_of(registry, mine, kb), CORPUS["vacation"], top_k=10
    )

    assert [h.payload["organization_id"] for h in result.hits] == [str(mine)]


async def test_knowledge_bases_outside_the_scope_are_not_searched(
    embedder: FastEmbedProvider, index: VectorIndex, registry: ProfileRegistry
) -> None:
    org, asked, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await index_corpus(embedder, index, registry, org, asked, {"payroll": CORPUS["payroll"]})
    await index_corpus(embedder, index, registry, org, other, {"vacation": CORPUS["vacation"]})

    result = await DenseRetriever(embedder, index).retrieve(
        scope_of(registry, org, asked), "vacation days", top_k=10
    )

    assert {h.knowledge_base_id for h in result.hits} == {asked}


class Untouchable:
    """An embedder that must not be called."""

    model = "untouchable"
    dimensions = 384

    async def embed_query(self, text: str) -> Any:
        raise AssertionError("embedded although there was nothing to search")

    async def embed_documents(self, texts: Any) -> Any:
        raise AssertionError("not expected")

    async def aclose(self) -> None:
        return None


async def test_an_empty_scope_returns_nothing_and_embeds_nothing(
    index: VectorIndex, registry: ProfileRegistry
) -> None:
    result = await DenseRetriever(Untouchable(), index).retrieve(
        scope_of(registry, uuid.uuid4()), "anything", top_k=5
    )
    assert result.hits == []


# --- the question ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "code"),
    [
        ("", "QUERY_EMPTY"),
        ("   \n\t ", "QUERY_EMPTY"),
        ("x" * (MAX_QUERY_CHARACTERS + 1), "QUERY_TOO_LONG"),
    ],
)
async def test_an_empty_or_too_long_question_is_refused(
    index: VectorIndex, registry: ProfileRegistry, question: str, code: str
) -> None:
    with pytest.raises(ValidationFailedError) as caught:
        await DenseRetriever(Untouchable(), index).retrieve(
            scope_of(registry, uuid.uuid4(), uuid.uuid4()), question, top_k=5
        )
    assert caught.value.code == code


@pytest.mark.parametrize("top_k", [0, -1, 201])
async def test_top_k_out_of_range_is_refused(
    index: VectorIndex, registry: ProfileRegistry, top_k: int
) -> None:
    with pytest.raises(ValidationFailedError, match="top_k"):
        await DenseRetriever(Untouchable(), index).retrieve(
            scope_of(registry, uuid.uuid4(), uuid.uuid4()), "question", top_k=top_k
        )


async def test_surrounding_whitespace_does_not_change_the_result(
    embedder: FastEmbedProvider, index: VectorIndex, registry: ProfileRegistry
) -> None:
    org, kb = uuid.uuid4(), uuid.uuid4()
    await index_corpus(embedder, index, registry, org, kb)
    retriever = DenseRetriever(embedder, index)
    scope = scope_of(registry, org, kb)

    padded = await retriever.retrieve(scope, "  When do we get our pay?\n", top_k=3)
    plain = await retriever.retrieve(scope, "When do we get our pay?", top_k=3)

    assert [h.id for h in padded.hits] == [h.id for h in plain.hits]


class Recording(Untouchable):
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def embed_query(self, text: str) -> Any:
        self.texts.append(text)
        return [1.0] + [0.0] * 383


async def test_the_trimmed_question_is_what_gets_embedded(
    index: VectorIndex, registry: ProfileRegistry
) -> None:
    """The local tokenizer ignores surrounding whitespace, a remote API might not."""
    recording = Recording()
    await DenseRetriever(recording, index).retrieve(
        scope_of(registry, uuid.uuid4(), uuid.uuid4()), "  When is payday?\t ", top_k=3
    )
    assert recording.texts == ["When is payday?"]


# --- outages --------------------------------------------------------------------------------


class Busy(Untouchable):
    async def embed_query(self, text: str) -> Any:
        raise EmbeddingUnavailableError("busy")


async def test_an_unavailable_embedder_is_a_retryable_error(
    index: VectorIndex, registry: ProfileRegistry
) -> None:
    with pytest.raises(EmbeddingServiceUnavailableError) as caught:
        await DenseRetriever(Busy(), index).retrieve(
            scope_of(registry, uuid.uuid4(), uuid.uuid4()), "question", top_k=5
        )
    assert caught.value.code == "EMBEDDING_UNAVAILABLE"


async def test_an_unreachable_index_is_a_retryable_error(
    embedder: FastEmbedProvider, test_settings: Settings, registry: ProfileRegistry
) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    down = VectorIndex.create(test_settings, transport=httpx.MockTransport(refused))
    try:
        with pytest.raises(SearchIndexUnavailableError) as caught:
            await DenseRetriever(embedder, down).retrieve(
                scope_of(registry, uuid.uuid4(), uuid.uuid4()), "question", top_k=5
            )
    finally:
        await down.aclose()
    assert caught.value.code == "INDEX_UNAVAILABLE"


# --- the API process ------------------------------------------------------------------------


async def test_the_api_does_not_load_the_model_until_a_search(api_app: FastAPI) -> None:
    embedder = api_app.state.embedder
    assert isinstance(embedder, FastEmbedProvider)
    assert embedder._model is None
    assert isinstance(api_app.state.vector_index, VectorIndex)
    assert api_app.state.profiles.active.name == "bge-small-en-v1.5__384__v1"
