"""Keeping the vector index consistent with PostgreSQL (TASK-07.06).

PostgreSQL is the source of truth (ADR-002); Qdrant is repaired from it. A periodic check,
per organization (a random selection each run, so all are covered over a few runs):

1. **Orphans**: points whose document no longer exists in PostgreSQL (a crash between
   purge and row deletion, an organization removed, manual changes): purged.
2. **Leftovers**: points of FAILED documents (a job that failed for good after writing
   some vectors): purged. Search only serves READY documents anyway; this frees space.
3. **Mismatches**: a READY document whose number of points differs from its chunk count
   (lost or extra points): queued for re-processing, which rewrites its points exactly.

Documents in flux (PENDING, PROCESSING, DELETING) are left alone: their job decides.

Races are avoided by the order of reads. Qdrant is read **before** PostgreSQL: a document's
rows are always written before its points and removed after them, so a document that
appears in the index during the check is already in PostgreSQL when PostgreSQL is read and
is never mistaken for an orphan. A mismatch is counted again just before it is acted on,
in case its job finished between the two reads, and the re-processing request is made
under the document's row lock, only if it is still READY, and is refused by the
one-active-job index if a job already exists.

Only the active profile's collection is checked; collections of older profiles are
handled by reindexing (TASK-07.08).
"""

import random
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from anyio import to_thread
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.models import Document, DocumentStatus, JobStatus, JobType, ProcessingJob
from app.rag.embeddings.profiles import EmbeddingProfile
from app.rag.index.services import IndexingServices
from app.rag.index.vector_index import TenantScope
from app.repositories.documents import DocumentRepository
from app.workers.queue import JobQueue

logger = get_logger("cortex.consistency")

PURGE_BATCH = 100  # document ids per delete request


@dataclass(frozen=True, slots=True)
class IndexReport:
    organizations_checked: int = 0
    orphan_documents_purged: int = 0
    failed_documents_purged: int = 0
    documents_reindexed: int = 0
    reindex_skipped: int = 0  # changed meanwhile, or already has an active job
    reindex_enqueue_failures: int = 0


@dataclass
class _Tally:
    orphans: int = 0
    failed: int = 0
    reindexed: int = 0
    skipped: int = 0
    enqueue_failures: int = 0


async def reconcile_index(
    factory: async_sessionmaker[AsyncSession],
    indexing: IndexingServices,
    queue: JobQueue,
    *,
    max_organizations: int,
    rng: random.Random | None = None,
) -> IndexReport:
    """Check up to ``max_organizations`` organizations and repair what is wrong.
    Idempotent: a second run right after finds nothing more to do (re-processing jobs
    already queued are not queued twice)."""
    profile = indexing.registry.active
    with_points = await indexing.index.organizations_with_points(profile)
    async with factory() as session:
        with_documents = await session.scalars(
            select(Document.organization_id)
            .where(
                Document.status == DocumentStatus.READY,
                Document.embedding_profile == profile.name,
            )
            .distinct()
        )
        organizations = sorted(set(with_points) | set(with_documents))
        await session.commit()
    (rng or random.Random()).shuffle(organizations)  # noqa: S311 (fair sampling, not security)
    chosen = organizations[:max_organizations]

    tally = _Tally()
    for organization_id in chosen:
        await _reconcile_organization(factory, indexing, queue, profile, organization_id, tally)
    report = IndexReport(
        organizations_checked=len(chosen),
        orphan_documents_purged=tally.orphans,
        failed_documents_purged=tally.failed,
        documents_reindexed=tally.reindexed,
        reindex_skipped=tally.skipped,
        reindex_enqueue_failures=tally.enqueue_failures,
    )
    logger.info("index.reconcile_done", **asdict(report))
    return report


async def _reconcile_organization(
    factory: async_sessionmaker[AsyncSession],
    indexing: IndexingServices,
    queue: JobQueue,
    profile: EmbeddingProfile,
    organization_id: uuid.UUID,
    tally: _Tally,
) -> None:
    index = indexing.index
    points = await index.document_point_counts(profile, TenantScope(organization_id))  # FIRST
    async with factory() as session:
        rows = (
            await session.execute(
                select(
                    Document.id, Document.status, Document.chunk_count, Document.embedding_profile
                ).where(Document.organization_id == organization_id)
            )
        ).all()
        await session.commit()
    documents = {row.id: row for row in rows}

    orphans = [d for d in points if d not in documents]
    failed = [d for d in points if d in documents and documents[d].status is DocumentStatus.FAILED]
    await _purge(indexing, profile, organization_id, orphans)
    await _purge(indexing, profile, organization_id, failed)
    tally.orphans += len(orphans)
    tally.failed += len(failed)
    if orphans or failed:
        logger.warning(
            "index.points_purged",
            organization_id=str(organization_id),
            orphan_documents=len(orphans),
            failed_documents=len(failed),
        )

    for row in rows:
        if row.status is not DocumentStatus.READY or row.embedding_profile != profile.name:
            continue
        if points.get(row.id, 0) == row.chunk_count:
            continue
        # Count again: its job may have finished between the two reads above.
        scope = TenantScope(organization_id, document_ids=(row.id,))
        if await index.count(profile, scope) == row.chunk_count:
            continue
        await _reindex(factory, queue, organization_id, row.id, tally)


async def _purge(
    indexing: IndexingServices,
    profile: EmbeddingProfile,
    organization_id: uuid.UUID,
    document_ids: Sequence[uuid.UUID],
) -> None:
    for start in range(0, len(document_ids), PURGE_BATCH):
        batch = tuple(document_ids[start : start + PURGE_BATCH])
        await indexing.index.delete(profile, TenantScope(organization_id, document_ids=batch))


async def _reindex(
    factory: async_sessionmaker[AsyncSession],
    queue: JobQueue,
    organization_id: uuid.UUID,
    document_id: uuid.UUID,
    tally: _Tally,
) -> None:
    """A new INGEST job for a READY document whose points are wrong (like a user's
    reprocess, but only if the document is still READY when its row is locked)."""
    async with factory() as session:
        document = await DocumentRepository(session).lock_visible(organization_id, document_id)
        if document is None or document.status is not DocumentStatus.READY:
            await session.rollback()
            tally.skipped += 1
            return
        document.status = DocumentStatus.PENDING
        job = ProcessingJob(
            organization_id=organization_id,
            document_id=document_id,
            job_type=JobType.INGEST,
            status=JobStatus.QUEUED,
        )
        session.add(job)
        try:
            await session.commit()
        except IntegrityError:  # an active job exists already: it will rewrite the points
            await session.rollback()
            tally.skipped += 1
            return
    logger.warning(
        "index.document_reindex_queued", document_id=str(document_id), job_id=str(job.id)
    )
    tally.reindexed += 1
    if not await to_thread.run_sync(queue.enqueue, job.id, JobType.INGEST):
        tally.enqueue_failures += 1  # stays QUEUED: the job reconciler enqueues it later
