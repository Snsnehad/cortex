"""Per-scope keyword weights (TASK-08.06, ADR-033): the BM25 IDF from PostgreSQL, counting
exactly the chunks a search can return."""

import math
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import DocumentChunk, DocumentStatus, KnowledgeBase
from app.models.document import chunk_id
from app.rag.embeddings.profiles import EmbeddingProfile
from app.rag.retrieval.scope import SearchScope
from app.rag.retrieval.term_stats import bm25_idf, scope_idf
from tests.integration.api_helpers import team
from tests.integration.db_helpers import TEST_EMBEDDING_PROFILE, add_all_and_commit, new_document
from tests.integration.factories import create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]
PROFILE = EmbeddingProfile(TEST_EMBEDDING_PROFILE, "fastembed", "BAAI/bge-small-en-v1.5", 384, 2)
A, B, C = 101, 202, 4_000_000_000  # term ids (BM25 hashes are unsigned 32-bit)


async def chunk_with_terms(
    factory: Factory,
    kb: KnowledgeBase,
    terms: list[int] | None,
    *,
    status: DocumentStatus = DocumentStatus.READY,
    profile: str = TEST_EMBEDDING_PROFILE,
) -> None:
    document = new_document(kb, content=str(uuid.uuid4()), status=status)
    chunk = DocumentChunk(
        id=chunk_id(document.id, profile, 0),
        organization_id=kb.organization_id,
        knowledge_base_id=kb.id,
        document_id=document.id,
        embedding_profile=profile,
        chunk_index=0,
        text="x",
        token_count=1,
        char_start=0,
        char_end=1,
        content_hash="0" * 64,
        indexed_at=datetime.now(UTC),
        sparse_term_ids=terms,
    )
    await add_all_and_commit(factory, document, chunk)


def scope_for(*kbs: KnowledgeBase) -> SearchScope:
    return SearchScope(kbs[0].organization_id, PROFILE, tuple(kb.id for kb in kbs))


async def idf(factory: Factory, scope: SearchScope, terms: list[int]) -> dict[int, float]:
    async with factory() as session:
        return await scope_idf(session, scope, terms)


@pytest.fixture
async def kb(session_factory: Factory) -> KnowledgeBase:
    return await create_kb(session_factory, (await team(session_factory))["org"])


def test_the_formula_is_bm25s() -> None:
    assert bm25_idf(10, 1) == pytest.approx(math.log((10 - 1 + 0.5) / (1 + 0.5) + 1))
    assert bm25_idf(10, 1) > bm25_idf(10, 5) > bm25_idf(10, 10) > 0  # rarer weighs more


async def test_weights_count_the_scopes_chunks(session_factory: Factory, kb: KnowledgeBase) -> None:
    for terms in ([A, B], [A], [A], [B, C], [C]):
        await chunk_with_terms(session_factory, kb, terms)

    weights = await idf(session_factory, scope_for(kb), [A, B, C, 999])

    # N = 5 chunks; A in 3, B in 2, C in 2; 999 in none (left out).
    assert weights == pytest.approx({A: bm25_idf(5, 3), B: bm25_idf(5, 2), C: bm25_idf(5, 2)})


async def test_only_what_a_search_can_return_is_counted(
    session_factory: Factory, kb: KnowledgeBase
) -> None:
    await chunk_with_terms(session_factory, kb, [A])
    await chunk_with_terms(session_factory, kb, [B])
    # None of these may count: not READY, no term ids, another profile.
    for status in (DocumentStatus.DELETING, DocumentStatus.PROCESSING, DocumentStatus.FAILED):
        await chunk_with_terms(session_factory, kb, [A], status=status)
    await chunk_with_terms(session_factory, kb, None)
    await chunk_with_terms(session_factory, kb, [A], profile="old-model__768__v1")

    weights = await idf(session_factory, scope_for(kb), [A, B])

    assert weights == pytest.approx({A: bm25_idf(2, 1), B: bm25_idf(2, 1)})


async def test_other_knowledge_bases_and_organizations_never_count(
    session_factory: Factory, kb: KnowledgeBase
) -> None:
    await chunk_with_terms(session_factory, kb, [A])
    await chunk_with_terms(session_factory, kb, [B])
    sibling = await create_kb(session_factory, (await _org(session_factory, kb)))
    stranger = await create_kb(session_factory, (await team(session_factory))["org"])
    for _ in range(20):
        await chunk_with_terms(session_factory, sibling, [A])
        await chunk_with_terms(session_factory, stranger, [A])

    alone = await idf(session_factory, scope_for(kb), [A, B])
    with_sibling = await idf(session_factory, scope_for(kb, sibling), [A, B])

    assert alone == pytest.approx({A: bm25_idf(2, 1), B: bm25_idf(2, 1)})
    # Searching both knowledge bases counts both: 22 chunks, A in 21.
    assert with_sibling == pytest.approx({A: bm25_idf(22, 21), B: bm25_idf(22, 1)})


async def test_a_scope_wrongly_holding_another_organizations_kb_counts_nothing_of_it(
    session_factory: Factory, kb: KnowledgeBase
) -> None:
    """Defence in depth: the scope resolver never does this, but the organization is
    checked here too."""
    await chunk_with_terms(session_factory, kb, [A])
    foreign = await create_kb(session_factory, (await team(session_factory))["org"])
    for _ in range(5):
        await chunk_with_terms(session_factory, foreign, [A])
    wrong = SearchScope(kb.organization_id, PROFILE, (kb.id, foreign.id))

    assert await idf(session_factory, wrong, [A]) == pytest.approx({A: bm25_idf(1, 1)})


async def _org(factory: Factory, kb: KnowledgeBase) -> Any:
    from app.models import Organization

    async with factory() as session:
        return await session.get(Organization, kb.organization_id)


async def test_nothing_to_weigh(session_factory: Factory, kb: KnowledgeBase) -> None:
    await chunk_with_terms(session_factory, kb, [A])
    assert await idf(session_factory, scope_for(kb), []) == {}
    assert await idf(session_factory, SearchScope(kb.organization_id, PROFILE, ()), [A]) == {}
    assert await idf(session_factory, scope_for(kb), [A, A]) == pytest.approx({A: bm25_idf(1, 1)})


async def test_large_unsigned_term_ids_round_trip(
    session_factory: Factory, kb: KnowledgeBase
) -> None:
    await chunk_with_terms(session_factory, kb, [C, 2**32 - 1])
    weights = await idf(session_factory, scope_for(kb), [C, 2**32 - 1])
    assert set(weights) == {C, 2**32 - 1}
