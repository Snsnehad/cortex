"""The vector index kept consistent with PostgreSQL (TASK-07.06): injected orphan, leftover,
missing and extra points are repaired; documents in flux are left alone.

Uses the `indexing` fixture: fake models and the real Qdrant, in this test's own
collections (removed afterwards).
"""

import random
import uuid
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    Document,
    DocumentStatus,
    JobStatus,
    JobType,
    KnowledgeBase,
    ProcessingJob,
)
from app.rag.embeddings import FakeEmbedder
from app.rag.index.services import IndexingServices
from app.rag.index.vector_index import IndexedChunk, TenantScope
from app.workers.consistency import IndexReport, reconcile_index
from tests.integration.api_helpers import RecordingJobQueue, team
from tests.integration.db_helpers import add_all_and_commit
from tests.integration.factories import create_document, create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def kb(session_factory: Factory) -> KnowledgeBase:
    t = await team(session_factory)
    return await create_kb(session_factory, t["org"])


async def document(
    factory: Factory,
    indexing: IndexingServices,
    kb: KnowledgeBase,
    *,
    status: DocumentStatus = DocumentStatus.READY,
    chunks: int = 4,
) -> Document:
    """A document row as a finished ingest leaves it (chunk count, profile)."""
    created = await create_document(factory, kb, status=status)
    async with factory() as session:
        await session.execute(
            update(Document)
            .where(Document.id == created.id)
            .values(chunk_count=chunks, embedding_profile=indexing.registry.active.name)
        )
        await session.commit()
    return created


async def give_points(
    indexing: IndexingServices,
    organization_id: uuid.UUID,
    knowledge_base_id: uuid.UUID,
    document_id: uuid.UUID,
    count: int,
) -> None:
    embedder = FakeEmbedder(indexing.registry.active.dimensions)
    await indexing.index.upsert(
        indexing.registry.active,
        [
            IndexedChunk(
                id=uuid.uuid5(document_id, f"{organization_id}:{i}"),  # distinct per org
                organization_id=organization_id,
                knowledge_base_id=knowledge_base_id,
                document_id=document_id,
                chunk_index=i,
                dense=embedder.vector(f"{document_id} {i}"),
            )
            for i in range(count)
        ],
    )


async def points(
    indexing: IndexingServices, organization_id: uuid.UUID, document_id: uuid.UUID
) -> int:
    return await indexing.index.count(
        indexing.registry.active, TenantScope(organization_id, document_ids=(document_id,))
    )


async def run(
    factory: Factory, indexing: IndexingServices, queue: Any = None, max_organizations: int = 100
) -> IndexReport:
    return await reconcile_index(
        factory,
        indexing,
        queue or RecordingJobQueue(),
        max_organizations=max_organizations,
        rng=random.Random(1),
    )


async def status_of(factory: Factory, document_id: uuid.UUID) -> DocumentStatus:
    async with factory() as session:
        found = await session.get(Document, document_id, populate_existing=True)
        assert found is not None
        return found.status


async def jobs_of(factory: Factory, document_id: uuid.UUID) -> list[ProcessingJob]:
    async with factory() as session:
        return list(
            await session.scalars(
                select(ProcessingJob).where(ProcessingJob.document_id == document_id)
            )
        )


# --- nothing to do --------------------------------------------------------------------------


async def test_a_consistent_index_is_left_alone(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase
) -> None:
    doc = await document(session_factory, indexing, kb, chunks=4)
    await give_points(indexing, kb.organization_id, kb.id, doc.id, 4)

    report = await run(session_factory, indexing)

    assert report == IndexReport(organizations_checked=1)
    assert await points(indexing, kb.organization_id, doc.id) == 4
    assert await jobs_of(session_factory, doc.id) == []


async def test_an_empty_index_and_database_check_nothing(
    session_factory: Factory, indexing: IndexingServices
) -> None:
    assert await run(session_factory, indexing) == IndexReport()


# --- purges ---------------------------------------------------------------------------------


async def test_orphan_points_are_purged_and_others_kept(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase
) -> None:
    doc = await document(session_factory, indexing, kb, chunks=3)
    await give_points(indexing, kb.organization_id, kb.id, doc.id, 3)
    gone = uuid.uuid4()  # a document no longer in PostgreSQL
    await give_points(indexing, kb.organization_id, kb.id, gone, 5)

    report = await run(session_factory, indexing)

    assert report.orphan_documents_purged == 1
    assert await points(indexing, kb.organization_id, gone) == 0
    assert await points(indexing, kb.organization_id, doc.id) == 3


async def test_points_of_an_organization_with_no_documents_are_found_and_purged(
    session_factory: Factory, indexing: IndexingServices
) -> None:
    ghost_org, ghost_doc = uuid.uuid4(), uuid.uuid4()
    await give_points(indexing, ghost_org, uuid.uuid4(), ghost_doc, 2)

    report = await run(session_factory, indexing)

    assert (report.organizations_checked, report.orphan_documents_purged) == (1, 1)
    assert await points(indexing, ghost_org, ghost_doc) == 0


async def test_points_of_failed_documents_are_purged(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase
) -> None:
    failed = await document(session_factory, indexing, kb, status=DocumentStatus.FAILED)
    await give_points(indexing, kb.organization_id, kb.id, failed.id, 2)

    report = await run(session_factory, indexing)

    assert report.failed_documents_purged == 1
    assert await points(indexing, kb.organization_id, failed.id) == 0
    assert await status_of(session_factory, failed.id) is DocumentStatus.FAILED


async def test_many_orphans_are_purged_in_batches(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase
) -> None:
    orphans = [uuid.uuid4() for _ in range(130)]  # more than one purge batch (100)
    for orphan in orphans:
        await give_points(indexing, kb.organization_id, kb.id, orphan, 1)

    report = await run(session_factory, indexing)

    assert report.orphan_documents_purged == 130
    assert (
        await indexing.index.count(indexing.registry.active, TenantScope(kb.organization_id)) == 0
    )


# --- re-indexing ----------------------------------------------------------------------------


@pytest.mark.parametrize(("chunks", "indexed"), [(4, 2), (4, 0), (4, 6)])
async def test_a_ready_document_with_wrong_points_is_reindexed(
    session_factory: Factory,
    indexing: IndexingServices,
    kb: KnowledgeBase,
    chunks: int,
    indexed: int,
) -> None:
    doc = await document(session_factory, indexing, kb, chunks=chunks)
    await give_points(indexing, kb.organization_id, kb.id, doc.id, indexed)
    queue = RecordingJobQueue()

    report = await run(session_factory, indexing, queue)

    assert report.documents_reindexed == 1
    [job] = await jobs_of(session_factory, doc.id)
    assert (job.job_type, job.status) == (JobType.INGEST, JobStatus.QUEUED)
    assert queue.enqueued == [job.id]
    assert await status_of(session_factory, doc.id) is DocumentStatus.PENDING

    again = await run(session_factory, indexing, queue)  # idempotent: queued once
    assert again.documents_reindexed == 0
    assert len(await jobs_of(session_factory, doc.id)) == 1


@pytest.mark.parametrize(
    "status", [DocumentStatus.PENDING, DocumentStatus.PROCESSING, DocumentStatus.DELETING]
)
async def test_documents_in_flux_are_left_to_their_job(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase, status: DocumentStatus
) -> None:
    doc = await document(session_factory, indexing, kb, status=status, chunks=4)
    await give_points(indexing, kb.organization_id, kb.id, doc.id, 1)

    report = await run(session_factory, indexing)

    assert report == IndexReport(organizations_checked=1)
    assert await points(indexing, kb.organization_id, doc.id) == 1
    assert await jobs_of(session_factory, doc.id) == []


async def test_a_document_of_another_profile_is_not_judged_by_this_collection(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase
) -> None:
    """Its organization is checked (it has a current document too), but the old-profile
    document has no points here by design and must not be re-indexed for that."""
    current = await document(session_factory, indexing, kb, chunks=2)
    await give_points(indexing, kb.organization_id, kb.id, current.id, 2)
    old = await document(session_factory, indexing, kb, chunks=4)
    async with session_factory() as session:
        await session.execute(
            update(Document).where(Document.id == old.id).values(embedding_profile="old__768__v1")
        )
        await session.commit()

    report = await run(session_factory, indexing)

    assert report == IndexReport(organizations_checked=1)
    assert await jobs_of(session_factory, old.id) == []


async def test_a_document_that_changed_before_the_lock_is_skipped(
    session_factory: Factory,
    indexing: IndexingServices,
    kb: KnowledgeBase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """READY when read, but a reprocess started before the row was locked."""
    doc = await document(session_factory, indexing, kb, chunks=4)
    real_count = indexing.index.count

    async def recount_while_a_reprocess_starts(profile: Any, scope: TenantScope) -> int:
        async with session_factory() as session:
            await session.execute(
                update(Document)
                .where(Document.id == doc.id)
                .values(status=DocumentStatus.PROCESSING)
            )
            await session.commit()
        return await real_count(profile, scope)

    monkeypatch.setattr(indexing.index, "count", recount_while_a_reprocess_starts)
    report = await run(session_factory, indexing)

    assert (report.documents_reindexed, report.reindex_skipped) == (0, 1)
    assert await jobs_of(session_factory, doc.id) == []
    assert await status_of(session_factory, doc.id) is DocumentStatus.PROCESSING


async def test_a_job_that_finished_between_the_reads_is_not_reindexed(
    session_factory: Factory,
    indexing: IndexingServices,
    kb: KnowledgeBase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The facet saw 2 points, but by the recount the job had written all 4."""
    doc = await document(session_factory, indexing, kb, chunks=4)
    await give_points(indexing, kb.organization_id, kb.id, doc.id, 2)

    async def recount(profile: Any, scope: TenantScope) -> int:
        return 4

    monkeypatch.setattr(indexing.index, "count", recount)
    report = await run(session_factory, indexing)

    assert report.documents_reindexed == 0
    assert await jobs_of(session_factory, doc.id) == []


async def test_a_document_that_already_has_a_job_is_skipped(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase
) -> None:
    doc = await document(session_factory, indexing, kb, chunks=4)
    active = ProcessingJob(
        organization_id=kb.organization_id,
        document_id=doc.id,
        job_type=JobType.INGEST,
        status=JobStatus.QUEUED,
    )
    await add_all_and_commit(session_factory, active)

    report = await run(session_factory, indexing)

    assert (report.documents_reindexed, report.reindex_skipped) == (0, 1)
    assert [j.id for j in await jobs_of(session_factory, doc.id)] == [active.id]
    assert await status_of(session_factory, doc.id) is DocumentStatus.READY  # rolled back


async def test_a_broker_outage_leaves_the_job_for_the_job_reconciler(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase
) -> None:
    doc = await document(session_factory, indexing, kb, chunks=4)

    report = await run(session_factory, indexing, RecordingJobQueue(available=False))

    assert (report.documents_reindexed, report.reindex_enqueue_failures) == (1, 1)
    [job] = await jobs_of(session_factory, doc.id)
    assert job.status is JobStatus.QUEUED


# --- bounded work ---------------------------------------------------------------------------


async def test_at_most_the_configured_number_of_organizations_per_run(
    session_factory: Factory, indexing: IndexingServices
) -> None:
    for _ in range(3):
        await give_points(indexing, uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), 1)

    first = await run(session_factory, indexing, max_organizations=2)
    second = await run(session_factory, indexing, max_organizations=2)

    assert (first.organizations_checked, first.orphan_documents_purged) == (2, 2)
    assert (second.organizations_checked, second.orphan_documents_purged) == (1, 1)
    assert await indexing.index.organizations_with_points(indexing.registry.active) == []


async def test_counts_never_cross_organizations(
    session_factory: Factory, indexing: IndexingServices, kb: KnowledgeBase
) -> None:
    doc = await document(session_factory, indexing, kb, chunks=4)
    await give_points(indexing, kb.organization_id, kb.id, doc.id, 4)
    # The same document id under another organization (corrupt data): an orphan there.
    other = uuid.uuid4()
    await give_points(indexing, other, kb.id, doc.id, 3)

    report = await run(session_factory, indexing)

    assert (report.orphan_documents_purged, report.documents_reindexed) == (1, 0)
    assert await points(indexing, kb.organization_id, doc.id) == 4
    assert await points(indexing, other, doc.id) == 0
