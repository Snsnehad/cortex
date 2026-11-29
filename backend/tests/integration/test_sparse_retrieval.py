"""Sparse (keyword) retrieval with BM25, the real Qdrant and PostgreSQL (TASK-08.03,
per-scope IDF since TASK-08.06).

The acceptance case is identifiers: invoice numbers that differ by a transposed digit,
inside long, otherwise near-identical passages. They carry no meaning an embedding model
can use, but they are different words to BM25. Measured with these passages (2026-11-29):
BM25 ranks the right invoice first for 10 of 10 queries, dense retrieval for 4 of 10.

Keyword weights (IDF) come from PostgreSQL, over the search scope only (ADR-033), so the
corpus is written both to PostgreSQL (READY documents, chunks with their BM25 term ids)
and to Qdrant.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.errors import ValidationFailedError
from app.models import DocumentChunk, DocumentStatus, KnowledgeBase
from app.models.document import chunk_id
from app.rag.embeddings import EmbeddingUnavailableError
from app.rag.embeddings.base import SparseVector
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
from app.rag.retrieval.sparse import SparseResult, SparseRetriever
from app.rag.retrieval.term_stats import scope_idf
from tests.integration.api_helpers import team
from tests.integration.conftest import drop_collections
from tests.integration.db_helpers import add_all_and_commit, new_document
from tests.integration.factories import create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]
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


async def new_kb(factory: Factory, org: Any = None) -> KnowledgeBase:
    """A knowledge base in a new organization (or in ``org``)."""
    return await create_kb(factory, org or (await team(factory))["org"])


async def index_corpus(
    factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex | None,
    registry: ProfileRegistry,
    kb: KnowledgeBase,
    corpus: dict[str, str] = CORPUS,
) -> dict[uuid.UUID, str]:
    """Each passage as chunk 0 of a READY document: rows (with term ids) in PostgreSQL and,
    unless ``index`` is None, points in Qdrant. Returns document id → key."""
    profile = registry.active
    keys = list(corpus)
    texts = [corpus[k] for k in keys]
    sparse = await bm25.encode_documents(texts)
    documents = {}
    rows: list[Any] = []
    for key, text, vector in zip(keys, texts, sparse, strict=True):
        document = new_document(kb, content=f"{key}-{uuid.uuid4()}", status=DocumentStatus.READY)
        documents[document.id] = key
        rows += [
            document,
            DocumentChunk(
                id=chunk_id(document.id, profile.name, 0),
                organization_id=kb.organization_id,
                knowledge_base_id=kb.id,
                document_id=document.id,
                embedding_profile=profile.name,
                chunk_index=0,
                text=text,
                token_count=len(text.split()),
                char_start=0,
                char_end=len(text),
                content_hash="0" * 64,
                indexed_at=datetime.now(UTC),
                sparse_term_ids=list(vector.indices),
            ),
        ]
    await add_all_and_commit(factory, *rows)
    if index is not None:
        dense = await dense_model.embed_documents(texts)
        await index.upsert(
            profile,
            [
                IndexedChunk(
                    id=chunk_id(document_id, profile.name, 0),
                    organization_id=kb.organization_id,
                    knowledge_base_id=kb.id,
                    document_id=document_id,
                    chunk_index=0,
                    dense=d,
                    sparse=s,
                )
                for document_id, d, s in zip(documents, dense, sparse, strict=True)
            ],
        )
    return documents


def scope_of(registry: ProfileRegistry, org: uuid.UUID, *kbs: uuid.UUID) -> SearchScope:
    return SearchScope(organization_id=org, profile=registry.active, knowledge_base_ids=kbs)


def scope_for(registry: ProfileRegistry, *kbs: KnowledgeBase) -> SearchScope:
    return scope_of(registry, kbs[0].organization_id, *(kb.id for kb in kbs))


async def keywords(
    factory: Factory,
    encoder: Any,
    index: VectorIndex,
    scope: SearchScope,
    question: str,
    top_k: int = 5,
) -> SparseResult:
    async with factory() as session:
        return await SparseRetriever(encoder, index, session).retrieve(scope, question, top_k=top_k)


# --- where keywords win ---------------------------------------------------------------------


async def test_identifiers_are_found_by_keywords_where_dense_retrieval_is_weak(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    kb = await new_kb(session_factory)
    documents = await index_corpus(session_factory, bm25, dense_model, index, registry, kb)
    scope = scope_for(registry, kb)
    sparse_first = dense_first = 0

    for question, key in QUERIES:
        sparse = await keywords(session_factory, bm25, index, scope, question)
        dense = await DenseRetriever(dense_model, index).retrieve(scope, question, top_k=5)
        sparse_first += documents[sparse.hits[0].document_id] == key
        dense_first += documents[dense.hits[0].document_id] == key
        if question.isdigit():  # a bare number matches exactly one passage
            assert [documents[h.document_id] for h in sparse.hits] == [key]

    assert sparse_first == len(QUERIES)  # 10 of 10
    assert dense_first <= len(QUERIES) - 3  # measured 4 of 10: clearly weaker here


async def test_words_are_stemmed_and_rare_words_weigh_more(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    kb = await new_kb(session_factory)
    documents = await index_corpus(session_factory, bm25, dense_model, index, registry, kb)

    result = await keywords(
        session_factory, bm25, index, scope_for(registry, kb), "catalogue printing", top_k=6
    )

    # "catalogues" (stemmed) appears in one passage only; "printed" in two.
    assert documents[result.hits[0].document_id] == "d"
    assert result.terms == 2
    assert min(result.encode_ms, result.weigh_ms, result.search_ms) >= 0


async def test_top_k_limits_the_number_of_hits(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    kb = await new_kb(session_factory)
    await index_corpus(session_factory, bm25, dense_model, index, registry, kb)
    scope = scope_for(registry, kb)

    every = await keywords(session_factory, bm25, index, scope, "invoice warehouse", top_k=10)
    two = await keywords(session_factory, bm25, index, scope, "invoice warehouse", top_k=2)

    assert len(every.hits) == 6  # "invoice" is in every passage
    assert [h.id for h in two.hits] == [h.id for h in every.hits[:2]]


async def test_rarity_decides_the_ranking(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    """Without IDF, the chunk repeating a common word would win; with IDF from the scope,
    the chunk with the rare word wins, and every score is exactly Σ idf x chunk weight."""
    kb = await new_kb(session_factory)
    corpus = {
        "common": "lunch lunch lunch",
        "rare": "invoice approval deadline reminder for the quarterly audit",
        **{f"filler{i}": f"lunch menu number {i}" for i in range(5)},
    }
    documents = await index_corpus(session_factory, bm25, dense_model, index, registry, kb, corpus)
    scope = scope_for(registry, kb)

    result = await keywords(session_factory, bm25, index, scope, "lunch audit", top_k=10)

    assert documents[result.hits[0].document_id] == "rare"
    query = await bm25.encode_query("lunch audit")
    async with session_factory() as session:
        idf = await scope_idf(session, scope, query.indices)
    chunk_weights = {
        key: dict(zip(v.indices, v.values, strict=True))
        for key, v in zip(corpus, await bm25.encode_documents(list(corpus.values())), strict=True)
    }
    for hit in result.hits:
        weights = chunk_weights[documents[hit.document_id]]
        expected = sum(idf[t] * weights.get(t, 0.0) for t in idf)
        assert hit.score == pytest.approx(expected, rel=1e-5)


# --- per-scope weights: no organization affects another (ADR-033) ---------------------------


async def test_another_organizations_documents_never_change_your_scores(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    """The flaw found in TASK-08.05, reversed: with Qdrant's collection-wide IDF, another
    organization's 50 notes moved these scores (3.392 / 1.148 → 5.177 / 5.120)."""
    mine = await new_kb(session_factory)
    await index_corpus(session_factory, bm25, dense_model, index, registry, mine)
    scope = scope_for(registry, mine)
    questions = ["invoice catalogues on hold", "freight warehouse", "1084213 payment"]
    before = [
        [(h.id, h.score) for h in (await keywords(session_factory, bm25, index, scope, q)).hits]
        for q in questions
    ]

    theirs = await new_kb(session_factory)
    flood = {
        f"n{i}": f"Invoice note {i}: freight invoice on hold at the warehouse." for i in range(50)
    }
    await index_corpus(session_factory, bm25, dense_model, index, registry, theirs, flood)
    after = [
        [(h.id, h.score) for h in (await keywords(session_factory, bm25, index, scope, q)).hits]
        for q in questions
    ]

    assert after == before  # same chunks, same order, same scores, to the last digit


async def test_another_knowledge_base_of_the_same_organization_does_not_change_scores(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    """Weights are computed over the knowledge bases searched, not the whole organization."""
    first = await new_kb(session_factory)
    await index_corpus(session_factory, bm25, dense_model, index, registry, first)
    scope = scope_for(registry, first)
    before = (await keywords(session_factory, bm25, index, scope, "freight on hold")).hits

    second = await create_kb(session_factory, await _org_of(session_factory, first))
    flood = {f"n{i}": f"Freight note {i} is on hold." for i in range(30)}
    await index_corpus(session_factory, bm25, dense_model, index, registry, second, flood)
    after = (await keywords(session_factory, bm25, index, scope, "freight on hold")).hits

    assert [(h.id, h.score) for h in after] == [(h.id, h.score) for h in before]


async def _org_of(factory: Factory, kb: KnowledgeBase) -> Any:
    from app.models import Organization

    async with factory() as session:
        return await session.get(Organization, kb.organization_id)


# --- nothing to search ----------------------------------------------------------------------


async def test_a_question_of_stopwords_only_finds_nothing_and_searches_nothing(
    session_factory: Factory, bm25: Bm25Encoder, registry: ProfileRegistry, test_settings: Settings
) -> None:
    calls: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500)

    kb = await new_kb(session_factory)
    index = VectorIndex.create(test_settings, transport=httpx.MockTransport(record))
    try:
        result = await keywords(
            session_factory, bm25, index, scope_for(registry, kb), "what is the"
        )
    finally:
        await index.aclose()
    assert (result.hits, result.terms) == ([], 0)
    assert calls == []


async def test_words_no_document_in_the_scope_uses_find_nothing_and_search_nothing(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    registry: ProfileRegistry,
    test_settings: Settings,
) -> None:
    calls: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500)

    kb = await new_kb(session_factory)
    await index_corpus(session_factory, bm25, dense_model, None, registry, kb)
    index = VectorIndex.create(test_settings, transport=httpx.MockTransport(record))
    try:
        result = await keywords(
            session_factory, bm25, index, scope_for(registry, kb), "zebra xylophone"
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
    session_factory: Factory, index: VectorIndex, registry: ProfileRegistry
) -> None:
    result = await keywords(
        session_factory, Untouchable(), index, scope_of(registry, uuid.uuid4()), "invoice 1048213"
    )
    assert (result.hits, result.terms) == ([], 0)


# --- never outside the scope ----------------------------------------------------------------


async def test_another_organizations_passage_is_never_returned(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    mine, theirs = await new_kb(session_factory), await new_kb(session_factory)
    await index_corpus(
        session_factory, bm25, dense_model, index, registry, mine, {"a": CORPUS["a"]}
    )
    await index_corpus(
        session_factory, bm25, dense_model, index, registry, theirs, {"d": CORPUS["d"]}
    )

    result = await keywords(session_factory, bm25, index, scope_for(registry, mine), "1084213")

    assert result.hits == []  # the only passage with that number belongs to another org
    assert result.terms == 0  # and the number is unknown in this scope


async def test_knowledge_bases_outside_the_scope_are_not_searched(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    index: VectorIndex,
    registry: ProfileRegistry,
) -> None:
    asked = await new_kb(session_factory)
    other = await create_kb(session_factory, await _org_of(session_factory, asked))
    await index_corpus(
        session_factory, bm25, dense_model, index, registry, asked, {"a": CORPUS["a"]}
    )
    await index_corpus(
        session_factory, bm25, dense_model, index, registry, other, {"d": CORPUS["d"]}
    )

    result = await keywords(
        session_factory, bm25, index, scope_for(registry, asked), "invoice warehouse catalogues"
    )

    assert {h.knowledge_base_id for h in result.hits} == {asked.id}


# --- the question and errors ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "top_k", "code"),
    [("  ", 5, "QUERY_EMPTY"), ("x" * 2001, 5, "QUERY_TOO_LONG"), ("ok", 0, "VALIDATION_ERROR")],
)
async def test_bad_questions_and_top_k_are_refused(
    session_factory: Factory,
    index: VectorIndex,
    registry: ProfileRegistry,
    question: str,
    top_k: int,
    code: str,
) -> None:
    with pytest.raises(ValidationFailedError) as caught:
        await keywords(
            session_factory,
            Untouchable(),
            index,
            scope_of(registry, uuid.uuid4(), uuid.uuid4()),
            question,
            top_k=top_k,
        )
    assert caught.value.code == code


class Recording(Untouchable):
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def encode_query(self, text: str) -> Any:
        self.texts.append(text)
        return SparseVector((), ())


async def test_the_trimmed_question_is_what_gets_encoded(
    session_factory: Factory, index: VectorIndex, registry: ProfileRegistry
) -> None:
    recording = Recording()
    await keywords(
        session_factory,
        recording,
        index,
        scope_of(registry, uuid.uuid4(), uuid.uuid4()),
        "\t invoice 1048213  ",
        top_k=3,
    )
    assert recording.texts == ["invoice 1048213"]


class Busy(Untouchable):
    async def encode_query(self, text: str) -> Any:
        raise EmbeddingUnavailableError("busy")


async def test_an_unavailable_encoder_is_a_retryable_error(
    session_factory: Factory, index: VectorIndex, registry: ProfileRegistry
) -> None:
    with pytest.raises(EmbeddingServiceUnavailableError):
        await keywords(
            session_factory,
            Busy(),
            index,
            scope_of(registry, uuid.uuid4(), uuid.uuid4()),
            "invoice",
        )


async def test_an_unreachable_index_is_a_retryable_error(
    session_factory: Factory,
    bm25: Bm25Encoder,
    dense_model: FastEmbedProvider,
    test_settings: Settings,
    registry: ProfileRegistry,
) -> None:
    kb = await new_kb(session_factory)
    await index_corpus(session_factory, bm25, dense_model, None, registry, kb)  # rows only

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    down = VectorIndex.create(test_settings, transport=httpx.MockTransport(refused))
    try:
        with pytest.raises(SearchIndexUnavailableError):
            await keywords(session_factory, bm25, down, scope_for(registry, kb), "invoice 1048213")
    finally:
        await down.aclose()


async def test_the_api_does_not_load_bm25_until_a_search(api_app: FastAPI) -> None:
    encoder = api_app.state.sparse_encoder
    assert isinstance(encoder, Bm25Encoder)
    assert encoder._model is None
