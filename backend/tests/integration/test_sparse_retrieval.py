"""Sparse (keyword) retrieval with BM25 and the real Qdrant (TASK-08.03).

The acceptance case is identifiers: invoice numbers that differ by a transposed digit,
inside long, otherwise near-identical passages. They carry no meaning an embedding model
can use, but they are different words to BM25. Measured with these passages (2026-11-29):
BM25 ranks the right invoice first for 10 of 10 queries, dense retrieval for 4 of 10.
"""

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
from app.rag.embeddings.sparse import Bm25Encoder
from app.rag.index.vector_index import IndexedChunk, VectorIndex
from app.rag.retrieval.dense import (
    DenseRetriever,
    EmbeddingServiceUnavailableError,
    SearchIndexUnavailableError,
)
from app.rag.retrieval.scope import SearchScope
from app.rag.retrieval.sparse import SparseRetriever
from tests.integration.conftest import drop_collections

pytestmark = pytest.mark.anyio

MODEL_CACHE = str(Path(__file__).resolve().parents[3] / "model_cache")

BOILERPLATE = (
    "Accounts payable received this supplier invoice and matched it against the purchase "
    "order and the goods receipt. Payment is released in the next weekly run unless a "
    "dispute is open. Questions go to the finance shared mailbox. "
)
INVOICES = {
    "a": (
        "1048213",
        "Nordwind Logistik",
        "freight to the Hamburg warehouse",
        "on hold: quantity mismatch",
    ),
    "b": (
        "1048231",
        "Nordwind Logistik",
        "freight to the Munich warehouse",
        "approved for payment",
    ),
    "c": (
        "1042813",
        "Kessler Druck",
        "printed brochures for the trade fair",
        "approved for payment",
    ),
    "d": ("1084213", "Kessler Druck", "printed product catalogues", "on hold: missing receipt"),
    "e": ("1048321", "Alpen Catering", "lunch for the leadership offsite", "paid"),
    "f": ("1408213", "Alpen Catering", "coffee service for the training week", "paid"),
}
CORPUS = {
    key: BOILERPLATE + f"Invoice {number} from {who} for {what}. Status: {status}."
    for key, (number, who, what, status) in INVOICES.items()
}
QUERIES = [
    *((number, key) for key, (number, *_) in INVOICES.items()),
    ("what is the status of invoice 1048231", "b"),
    ("why is invoice 1084213 on hold", "d"),
    ("has invoice 1408213 been paid", "f"),
    ("invoice 1042813", "c"),
]


@pytest.fixture(scope="module")
def bm25() -> Bm25Encoder:
    return Bm25Encoder("Qdrant/bm25", cache_dir=MODEL_CACHE)


@pytest.fixture(scope="module")
def dense_model() -> FastEmbedProvider:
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
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
    organization_id: uuid.UUID,
    knowledge_base_id: uuid.UUID,
    corpus: dict[str, str] = CORPUS,
) -> dict[uuid.UUID, str]:
    keys = list(corpus)
    texts = [corpus[k] for k in keys]
    dense = await dense_model.embed_documents(texts)
    sparse = await bm25.encode_documents(texts)
    documents = {uuid.uuid4(): key for key in keys}
    await index.upsert(
        registry.active,
        [
            IndexedChunk(
                id=uuid.uuid5(document_id, f"{organization_id}:0"),
                organization_id=organization_id,
                knowledge_base_id=knowledge_base_id,
                document_id=document_id,
                chunk_index=0,
                dense=d,
                sparse=s,
            )
            for (document_id, _), d, s in zip(documents.items(), dense, sparse, strict=True)
        ],
    )
    return documents


def scope_of(registry: ProfileRegistry, org: uuid.UUID, *kbs: uuid.UUID) -> SearchScope:
    return SearchScope(organization_id=org, profile=registry.active, knowledge_base_ids=kbs)


# --- where keywords win ---------------------------------------------------------------------


async def test_identifiers_are_found_by_keywords_where_dense_retrieval_is_weak(
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    org, kb = uuid.uuid4(), uuid.uuid4()
    documents = await index_corpus(bm25, dense_model, index, registry, org, kb)
    scope = scope_of(registry, org, kb)
    sparse_first = dense_first = 0

    for question, key in QUERIES:
        sparse = await SparseRetriever(bm25, index).retrieve(scope, question, top_k=5)
        dense = await DenseRetriever(dense_model, index).retrieve(scope, question, top_k=5)
        sparse_first += documents[sparse.hits[0].document_id] == key
        dense_first += documents[dense.hits[0].document_id] == key
        if question.isdigit():  # a bare number matches exactly one passage
            assert [documents[h.document_id] for h in sparse.hits] == [key]

    assert sparse_first == len(QUERIES)  # 10 of 10
    assert dense_first <= len(QUERIES) - 3  # measured 4 of 10: clearly weaker here


async def test_words_are_stemmed_and_weighed(
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    org, kb = uuid.uuid4(), uuid.uuid4()
    documents = await index_corpus(bm25, dense_model, index, registry, org, kb)

    result = await SparseRetriever(bm25, index).retrieve(
        scope_of(registry, org, kb), "catalogue printing", top_k=6
    )

    # "catalogues" (stemmed) appears in one passage only; "printed" in two.
    assert documents[result.hits[0].document_id] == "d"
    assert result.terms == 2
    assert result.encode_ms >= 0
    assert result.search_ms >= 0


async def test_top_k_limits_the_number_of_hits(
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    org, kb = uuid.uuid4(), uuid.uuid4()
    await index_corpus(bm25, dense_model, index, registry, org, kb)
    retriever = SparseRetriever(bm25, index)

    every = await retriever.retrieve(scope_of(registry, org, kb), "invoice", top_k=10)
    two = await retriever.retrieve(scope_of(registry, org, kb), "invoice", top_k=2)

    assert len(every.hits) == 6  # the word is in every passage
    assert [h.id for h in two.hits] == [h.id for h in every.hits[:2]]


# --- nothing to search ----------------------------------------------------------------------


async def test_a_question_of_stopwords_only_finds_nothing_and_searches_nothing(
    bm25: Bm25Encoder, registry: ProfileRegistry, test_settings: Settings
) -> None:
    calls: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500)

    index = VectorIndex.create(test_settings, transport=httpx.MockTransport(record))
    try:
        result = await SparseRetriever(bm25, index).retrieve(
            scope_of(registry, uuid.uuid4(), uuid.uuid4()), "what is the", top_k=5
        )
    finally:
        await index.aclose()
    assert (result.hits, result.terms) == ([], 0)
    assert calls == []


class Untouchable:
    async def encode_query(self, text: str) -> Any:
        raise AssertionError("encoded although there was nothing to search")

    async def encode_documents(self, texts: Any) -> Any:
        raise AssertionError("not expected")

    async def aclose(self) -> None:
        return None


async def test_an_empty_scope_returns_nothing_and_encodes_nothing(
    index: VectorIndex, registry: ProfileRegistry
) -> None:
    result = await SparseRetriever(Untouchable(), index).retrieve(
        scope_of(registry, uuid.uuid4()), "invoice 1048213", top_k=5
    )
    assert (result.hits, result.terms) == ([], 0)


# --- never outside the scope ----------------------------------------------------------------


async def test_another_organizations_passage_is_never_returned(
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    mine, theirs, kb = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await index_corpus(bm25, dense_model, index, registry, mine, kb, {"a": CORPUS["a"]})
    await index_corpus(bm25, dense_model, index, registry, theirs, kb, {"d": CORPUS["d"]})

    result = await SparseRetriever(bm25, index).retrieve(
        scope_of(registry, mine, kb), "1084213", top_k=5
    )

    assert result.hits == []  # the only passage with that number belongs to another org


async def test_knowledge_bases_outside_the_scope_are_not_searched(
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    org, asked, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await index_corpus(bm25, dense_model, index, registry, org, asked, {"a": CORPUS["a"]})
    await index_corpus(bm25, dense_model, index, registry, org, other, {"d": CORPUS["d"]})

    result = await SparseRetriever(bm25, index).retrieve(
        scope_of(registry, org, asked), "invoice warehouse catalogues", top_k=5
    )

    assert {h.knowledge_base_id for h in result.hits} == {asked}


# --- the question and errors ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "top_k", "code"),
    [("  ", 5, "QUERY_EMPTY"), ("x" * 2001, 5, "QUERY_TOO_LONG"), ("ok", 0, "VALIDATION_ERROR")],
)
async def test_bad_questions_and_top_k_are_refused(
    index: VectorIndex, registry: ProfileRegistry, question: str, top_k: int, code: str
) -> None:
    with pytest.raises(ValidationFailedError) as caught:
        await SparseRetriever(Untouchable(), index).retrieve(
            scope_of(registry, uuid.uuid4(), uuid.uuid4()), question, top_k=top_k
        )
    assert caught.value.code == code


class Recording(Untouchable):
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def encode_query(self, text: str) -> Any:
        self.texts.append(text)
        from app.rag.embeddings.base import SparseVector

        return SparseVector((), ())


async def test_the_trimmed_question_is_what_gets_encoded(
    index: VectorIndex, registry: ProfileRegistry
) -> None:
    recording = Recording()
    await SparseRetriever(recording, index).retrieve(
        scope_of(registry, uuid.uuid4(), uuid.uuid4()), "\t invoice 1048213  ", top_k=3
    )
    assert recording.texts == ["invoice 1048213"]


class Busy(Untouchable):
    async def encode_query(self, text: str) -> Any:
        raise EmbeddingUnavailableError("busy")


async def test_an_unavailable_encoder_is_a_retryable_error(
    index: VectorIndex, registry: ProfileRegistry
) -> None:
    with pytest.raises(EmbeddingServiceUnavailableError):
        await SparseRetriever(Busy(), index).retrieve(
            scope_of(registry, uuid.uuid4(), uuid.uuid4()), "invoice", top_k=5
        )


async def test_an_unreachable_index_is_a_retryable_error(
    bm25: Bm25Encoder, test_settings: Settings, registry: ProfileRegistry
) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    down = VectorIndex.create(test_settings, transport=httpx.MockTransport(refused))
    try:
        with pytest.raises(SearchIndexUnavailableError):
            await SparseRetriever(bm25, down).retrieve(
                scope_of(registry, uuid.uuid4(), uuid.uuid4()), "invoice 1048213", top_k=5
            )
    finally:
        await down.aclose()


async def test_the_api_does_not_load_bm25_until_a_search(api_app: FastAPI) -> None:
    encoder = api_app.state.sparse_encoder
    assert isinstance(encoder, Bm25Encoder)
    assert encoder._model is None
