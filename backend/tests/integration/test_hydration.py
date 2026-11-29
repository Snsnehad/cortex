"""Hydration: hits become chunks only if PostgreSQL agrees, right now (TASK-08.04).

Hits are built by hand (as the vector index would return them, including stale or forged
payloads); the chunks live in PostgreSQL."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    Document,
    DocumentChunk,
    DocumentStatus,
    KnowledgeBase,
    Organization,
)
from app.models.document import chunk_id
from app.rag.embeddings.profiles import EmbeddingProfile
from app.rag.index.vector_index import Hit
from app.rag.retrieval.hydrate import RetrievedChunk, hydrate
from app.rag.retrieval.scope import SearchScope
from tests.integration.api_helpers import team
from tests.integration.db_helpers import TEST_EMBEDDING_PROFILE, add_all_and_commit, new_document
from tests.integration.factories import create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]
PROFILE = EmbeddingProfile(TEST_EMBEDDING_PROFILE, "fastembed", "BAAI/bge-small-en-v1.5", 384, 1)


async def document_with_chunks(
    factory: Factory,
    kb: KnowledgeBase,
    count: int = 3,
    *,
    status: DocumentStatus = DocumentStatus.READY,
    profile: str = TEST_EMBEDDING_PROFILE,
) -> tuple[Document, list[DocumentChunk]]:
    document = new_document(kb, content=f"doc-{uuid.uuid4()}", status=status)
    document.filename = f"policy-{document.id.hex[:6]}.pdf"
    chunks = [
        DocumentChunk(
            id=chunk_id(document.id, profile, i),
            organization_id=kb.organization_id,
            knowledge_base_id=kb.id,
            document_id=document.id,
            embedding_profile=profile,
            chunk_index=i,
            text=f"Chunk {i} of {document.filename}.",
            token_count=10 + i,
            char_start=i * 100,
            char_end=i * 100 + 50,
            page_start=i + 1,
            page_end=i + 1,
            section_path="Benefits > Vacation" if i == 0 else None,
            content_hash="0" * 64,
            indexed_at=datetime.now(UTC),
        )
        for i in range(count)
    ]
    await add_all_and_commit(factory, document, *chunks)
    return document, chunks


def hit(chunk: DocumentChunk, score: float, **payload: Any) -> Hit:
    """A hit as the index returns it; the payload may lie (stale or forged)."""
    return Hit(
        id=chunk.id,
        score=score,
        document_id=chunk.document_id,
        knowledge_base_id=chunk.knowledge_base_id,
        chunk_index=chunk.chunk_index,
        payload={"organization_id": str(chunk.organization_id), **payload},
    )


def scope_of(org: Organization, *kbs: KnowledgeBase) -> SearchScope:
    return SearchScope(
        organization_id=org.id, profile=PROFILE, knowledge_base_ids=tuple(k.id for k in kbs)
    )


@pytest.fixture
async def world(session_factory: Factory) -> dict[str, Any]:
    t = await team(session_factory)
    t["kb"] = await create_kb(session_factory, t["org"])
    return t


async def run(factory: Factory, scope: SearchScope, hits: list[Hit]) -> Any:
    async with factory() as session:
        return await hydrate(session, scope, hits)


# --- the normal case ------------------------------------------------------------------------


async def test_hits_become_chunks_in_the_indexs_order_with_its_scores(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    document, chunks = await document_with_chunks(session_factory, world["kb"], 3)
    hits = [hit(chunks[2], 0.9), hit(chunks[0], 0.8), hit(chunks[1], 0.4)]

    result = await run(session_factory, scope_of(world["org"], world["kb"]), hits)

    assert result.dropped == 0
    assert [c.chunk_id for c in result.chunks] == [chunks[2].id, chunks[0].id, chunks[1].id]
    assert [c.score for c in result.chunks] == [0.9, 0.8, 0.4]
    first = result.chunks[1]
    assert first == RetrievedChunk(
        chunk_id=chunks[0].id,
        score=0.8,
        document_id=document.id,
        knowledge_base_id=world["kb"].id,
        chunk_index=0,
        text=f"Chunk 0 of {document.filename}.",
        token_count=10,
        page_start=1,
        page_end=1,
        section_path="Benefits > Vacation",
        document_filename=document.filename,
    )


async def test_a_chunk_hit_twice_is_kept_once_at_its_best_rank(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    _, chunks = await document_with_chunks(session_factory, world["kb"], 2)
    hits = [hit(chunks[1], 0.9), hit(chunks[0], 0.7), hit(chunks[1], 0.3)]

    result = await run(session_factory, scope_of(world["org"], world["kb"]), hits)

    assert [(c.chunk_id, c.score) for c in result.chunks] == [
        (chunks[1].id, 0.9),
        (chunks[0].id, 0.7),
    ]
    assert result.dropped == 0


# --- dropped hits ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status",
    [
        DocumentStatus.DELETING,
        DocumentStatus.PENDING,
        DocumentStatus.PROCESSING,
        DocumentStatus.FAILED,
    ],
)
async def test_a_hit_of_a_document_that_is_not_ready_is_dropped(
    session_factory: Factory, world: dict[str, Any], status: DocumentStatus
) -> None:
    """The plan's case (DELETING), and the others: its points may linger in the index for a
    moment, its chunks are never shown."""
    _, ready = await document_with_chunks(session_factory, world["kb"], 1)
    _, gone = await document_with_chunks(session_factory, world["kb"], 2, status=status)

    result = await run(
        session_factory,
        scope_of(world["org"], world["kb"]),
        [hit(gone[0], 0.9), hit(ready[0], 0.8), hit(gone[1], 0.7)],
    )

    assert [c.chunk_id for c in result.chunks] == [ready[0].id]
    assert result.dropped == 2


async def test_a_document_deleted_after_the_search_started_is_dropped(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    document, chunks = await document_with_chunks(session_factory, world["kb"], 1)
    hits = [hit(chunks[0], 0.9)]
    async with session_factory() as session:  # the delete request lands between the two steps
        await session.execute(
            update(Document)
            .where(Document.id == document.id)
            .values(status=DocumentStatus.DELETING)
        )
        await session.commit()

    result = await run(session_factory, scope_of(world["org"], world["kb"]), hits)

    assert (result.chunks, result.dropped) == ([], 1)


async def test_another_organizations_chunk_is_dropped_whatever_the_payload_says(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    """A hit carrying our organization id but pointing at another organization's chunk
    (corrupt or forged payload): PostgreSQL decides, not the index."""
    other = await team(session_factory)
    other_kb = await create_kb(session_factory, other["org"])
    _, theirs = await document_with_chunks(session_factory, other_kb, 1)
    forged = hit(theirs[0], 0.99, organization_id=str(world["org"].id))
    forged = Hit(
        id=forged.id,
        score=forged.score,
        document_id=forged.document_id,
        knowledge_base_id=world["kb"].id,  # claims to be in our knowledge base
        chunk_index=0,
        payload=forged.payload,
    )

    result = await run(session_factory, scope_of(world["org"], world["kb"]), [forged])

    assert (result.chunks, result.dropped) == ([], 1)


async def test_a_scope_wrongly_holding_another_organizations_kb_still_leaks_nothing(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    """Defence in depth: the scope resolver never does this, but if a scope ever carried
    another organization's knowledge base id, hydration still checks the organization."""
    other = await team(session_factory)
    other_kb = await create_kb(session_factory, other["org"])
    _, theirs = await document_with_chunks(session_factory, other_kb, 1)
    wrong = SearchScope(
        organization_id=world["org"].id,
        profile=PROFILE,
        knowledge_base_ids=(world["kb"].id, other_kb.id),
    )

    result = await run(session_factory, wrong, [hit(theirs[0], 0.9)])

    assert (result.chunks, result.dropped) == ([], 1)


async def test_a_chunk_missing_from_postgresql_is_dropped(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    """A stale point (its document re-chunked into fewer chunks, cleanup still pending)."""
    _, chunks = await document_with_chunks(session_factory, world["kb"], 1)
    stale = Hit(
        id=uuid.uuid4(),
        score=0.95,
        document_id=chunks[0].document_id,
        knowledge_base_id=world["kb"].id,
        chunk_index=7,
        payload={"organization_id": str(world["org"].id)},
    )

    result = await run(
        session_factory, scope_of(world["org"], world["kb"]), [stale, hit(chunks[0], 0.5)]
    )

    assert [c.chunk_id for c in result.chunks] == [chunks[0].id]
    assert result.dropped == 1


async def test_knowledge_bases_outside_the_scope_or_deleted_are_dropped(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    second = await create_kb(session_factory, world["org"])
    _, in_scope = await document_with_chunks(session_factory, world["kb"], 1)
    _, outside = await document_with_chunks(session_factory, second, 1)
    hits = [hit(outside[0], 0.9), hit(in_scope[0], 0.8)]

    narrowed = await run(session_factory, scope_of(world["org"], world["kb"]), hits)
    assert [c.chunk_id for c in narrowed.chunks] == [in_scope[0].id]

    async with session_factory() as session:  # the KB is deleted while a search runs
        await session.execute(
            update(KnowledgeBase)
            .where(KnowledgeBase.id == world["kb"].id)
            .values(deleted_at=datetime.now(UTC))
        )
        await session.commit()
    both = await run(session_factory, scope_of(world["org"], world["kb"], second), hits)
    assert [c.chunk_id for c in both.chunks] == [outside[0].id]


async def test_a_chunk_of_another_embedding_profile_is_dropped(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    _, old = await document_with_chunks(
        session_factory, world["kb"], 1, profile="old-model__768__v1"
    )

    result = await run(session_factory, scope_of(world["org"], world["kb"]), [hit(old[0], 0.9)])

    assert (result.chunks, result.dropped) == ([], 1)


# --- nothing to do --------------------------------------------------------------------------


async def test_no_hits_or_an_empty_scope_gives_nothing(
    session_factory: Factory, world: dict[str, Any]
) -> None:
    _, chunks = await document_with_chunks(session_factory, world["kb"], 1)

    assert (await run(session_factory, scope_of(world["org"], world["kb"]), [])).chunks == []
    empty = await run(session_factory, scope_of(world["org"]), [hit(chunks[0], 0.9)])
    assert (empty.chunks, empty.dropped) == ([], 1)


async def test_many_hits_in_one_query(session_factory: Factory, world: dict[str, Any]) -> None:
    _, chunks = await document_with_chunks(session_factory, world["kb"], 120)
    hits = [hit(c, 1.0 - i / 1000) for i, c in enumerate(chunks)]

    result = await run(session_factory, scope_of(world["org"], world["kb"]), hits)

    assert [c.chunk_id for c in result.chunks] == [c.id for c in chunks]
