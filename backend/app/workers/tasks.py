"""Celery tasks. Each is a thin sync wrapper that runs an async function on the process's
event loop (``app.workers.runtime``). Delivery is at-least-once: every task is idempotent.

Tasks are ``shared_task``s so they bind to whichever Celery app is current (the production
app, or one built by a test with its own settings).
"""

import hashlib
import tempfile
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import aclosing, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import partial
from typing import IO, Any

from anyio import to_thread
from celery import Task, shared_task
from sqlalchemy import select, text, update

from app.core.logging import get_logger
from app.models import (
    Document,
    DocumentChunk,
    JobStage,
    JobStatus,
    JobType,
    KnowledgeBase,
    UsageEventType,
)
from app.rag.chunking.chunker import Chunk
from app.rag.embeddings.base import EmbeddingRequestError, EmbeddingUnavailableError
from app.rag.embeddings.profiles import (
    EmbeddingConfigurationError,
    ProfileMismatchError,
    ProfileRegistry,
)
from app.rag.index.vector_index import (
    IndexedChunk,
    TenantScope,
    VectorIndexError,
    VectorIndexUnavailableError,
)
from app.rag.ingestion import pipeline
from app.rag.ingestion.parsed import ExtractionError, ExtractionLimits
from app.rag.ingestion.pipeline import ChunkingOptions
from app.repositories.chunks import ChunkRepository
from app.repositories.jobs import JobRepository
from app.services.jobs import JobService
from app.services.usage import PriceTable, usage_event
from app.storage import ObjectNotFoundError, StorageUnavailableError
from app.workers.base import (
    JobLostError,
    JobRun,
    PermanentError,
    TransientError,
    execute_job_task,
)
from app.workers.consistency import IndexReport, reconcile_index
from app.workers.queue import (
    DELETE_TASK,
    INDEX_RECONCILE_TASK,
    INGEST_TASK,
    RECONCILE_TASK,
    CeleryJobQueue,
    JobQueue,
)
from app.workers.runtime import WorkerContext, run_async

logger = get_logger("cortex.worker")

PING_TASK = "cortex.ping"


async def _ping(context: WorkerContext) -> str:
    async with context.session_factory() as session:
        await session.execute(text("SELECT 1"))
    logger.info("worker.ping", pid=context.pid)
    return "pong"


@shared_task(name=PING_TASK)
def ping() -> str:
    """Health check: proves a worker can take a task and reach the database. Idempotent."""
    return run_async(_ping)


# --- ingest (TASK-06.06: extract → clean → chunk → store) -----------------------------------

FILE_MISSING = "FILE_MISSING"
FILE_CHANGED = "FILE_CHANGED"
STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"
SPOOL_IN_MEMORY_BYTES = 4 * 1024 * 1024  # larger files spill to a temporary file on disk


@dataclass(frozen=True, slots=True)
class _Source:
    storage_key: str
    mime_type: str
    content_hash: str
    knowledge_base_id: uuid.UUID
    uploaded_by_user_id: uuid.UUID | None
    options: ChunkingOptions


async def _load_source(run: JobRun) -> _Source:
    claim = run.claim
    async with run.session_factory() as session:
        row = (
            await session.execute(
                select(Document, KnowledgeBase)
                .join(
                    KnowledgeBase,
                    (KnowledgeBase.id == Document.knowledge_base_id)
                    & (KnowledgeBase.organization_id == Document.organization_id),
                )
                .where(
                    Document.id == claim.document_id,
                    Document.organization_id == claim.organization_id,
                )
            )
        ).first()
        await session.commit()  # read-only; end the transaction
    if row is None:  # deleted meanwhile (its job went with it)
        raise JobLostError(str(claim.job_id))
    document, knowledge_base = row
    try:  # never make vectors with a model the knowledge base was not built with
        ProfileRegistry(run.config).require(knowledge_base.embedding_profile)
    except ProfileMismatchError as exc:
        raise PermanentError(exc.code, exc.message) from exc
    return _Source(
        storage_key=document.storage_key,
        mime_type=document.mime_type,
        content_hash=document.content_hash,
        knowledge_base_id=knowledge_base.id,
        uploaded_by_user_id=document.uploaded_by_user_id,
        options=ChunkingOptions(
            embedding_profile=knowledge_base.embedding_profile,
            chunk_size_tokens=knowledge_base.chunk_size_tokens,
            chunk_overlap_tokens=knowledge_base.chunk_overlap_tokens,
            max_input_tokens=run.config.embeddings.max_input_tokens,
        ),
    )


async def _download(run: JobRun, source: _Source) -> IO[bytes]:
    """The stored file in a seekable buffer: memory up to SPOOL_IN_MEMORY_BYTES, a temporary
    file beyond. Checked against the hash recorded at upload."""
    buffer = tempfile.SpooledTemporaryFile(max_size=SPOOL_IN_MEMORY_BYTES)  # noqa: SIM115
    digest = hashlib.sha256()
    limit = run.config.storage.max_upload_bytes
    size = 0
    try:
        async with aclosing(run.storage.iter_chunks(source.storage_key)) as parts:
            async for part in parts:
                size += len(part)
                if size > limit:
                    break  # cannot match the hash; stop reading
                digest.update(part)
                buffer.write(part)
    except ObjectNotFoundError as exc:
        buffer.close()
        raise PermanentError(
            FILE_MISSING, "The stored file is missing. Upload the document again."
        ) from exc
    except StorageUnavailableError as exc:
        buffer.close()
        raise TransientError(STORAGE_UNAVAILABLE, "File storage is unavailable.") from exc
    except BaseException:
        buffer.close()
        raise
    if size > limit or digest.hexdigest() != source.content_hash:
        buffer.close()
        raise PermanentError(
            FILE_CHANGED,
            "The stored file does not match the uploaded one. Upload the document again.",
        )
    buffer.seek(0)
    return buffer


def _limits(run: JobRun) -> ExtractionLimits:
    ingestion = run.config.ingestion
    return ExtractionLimits(
        max_pages=ingestion.max_pages,
        max_characters=ingestion.max_characters,
        max_seconds=ingestion.max_extraction_seconds,
    )


EMBEDDING_UNAVAILABLE = "EMBEDDING_UNAVAILABLE"
EMBEDDING_FAILED = "EMBEDDING_FAILED"
EMBEDDING_CONFIGURATION_INVALID = "EMBEDDING_CONFIGURATION_INVALID"
INDEX_UNAVAILABLE = "INDEX_UNAVAILABLE"
INDEX_FAILED = "INDEX_FAILED"
EMBED_BATCH = 64  # chunks per embedding call; the lease is renewed after each batch


@contextmanager
def _indexing_errors() -> Iterator[None]:
    """Embedding and vector-index failures as job failures: temporary ones are retried,
    the rest fail the document with a clear code. Messages never contain text."""
    try:
        yield
    except EmbeddingUnavailableError as exc:
        raise TransientError(EMBEDDING_UNAVAILABLE, exc.message) from exc
    except EmbeddingRequestError as exc:
        raise PermanentError(EMBEDDING_FAILED, exc.message) from exc
    except EmbeddingConfigurationError as exc:
        raise PermanentError(EMBEDDING_CONFIGURATION_INVALID, str(exc)) from exc
    except VectorIndexUnavailableError as exc:
        raise TransientError(INDEX_UNAVAILABLE, str(exc)) from exc
    except VectorIndexError as exc:
        raise PermanentError(INDEX_FAILED, str(exc)) from exc


async def _embed(
    run: JobRun, chunks: Sequence[Chunk], knowledge_base_id: uuid.UUID
) -> list[IndexedChunk]:
    """Dense and sparse vectors for every chunk, in batches (stage EMBEDDING)."""
    claim, indexing = run.claim, run.indexing
    await run.heartbeat(JobStage.EMBEDDING)
    points: list[IndexedChunk] = []
    for start in range(0, len(chunks), EMBED_BATCH):
        batch = chunks[start : start + EMBED_BATCH]
        texts = [c.text for c in batch]
        with _indexing_errors():
            dense = await indexing.embedder.embed_documents(texts)
            sparse = await indexing.sparse.encode_documents(texts)
        points.extend(
            IndexedChunk(
                id=c.id,
                organization_id=claim.organization_id,
                knowledge_base_id=knowledge_base_id,
                document_id=claim.document_id,
                chunk_index=c.index,
                dense=d,
                sparse=s,
                page_start=c.page_start,
                page_end=c.page_end,
            )
            for c, d, s in zip(batch, dense, sparse, strict=True)
        )
        await run.heartbeat(JobStage.EMBEDDING)  # each batch may take a while
    return points


def _millis(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


async def _ingest(run: JobRun) -> dict[str, Any] | None:
    """Stages 1-3 of ingestion. The chunks replace the document's previous ones in one
    transaction that commits only while this worker holds the job; on success the job runner
    marks the job SUCCEEDED and the document READY (Phase 7 adds embedding before that)."""
    claim = run.claim
    await run.heartbeat(JobStage.EXTRACTING)
    source = await _load_source(run)

    started = time.perf_counter()
    file = await _download(run, source)
    try:
        extracted = await to_thread.run_sync(pipeline.extract, file, source.mime_type, _limits(run))
    except ExtractionError as exc:
        raise PermanentError(exc.code, exc.message) from exc
    finally:
        file.close()
    extract_ms = _millis(started)

    await run.heartbeat(JobStage.CHUNKING)
    started = time.perf_counter()
    with _indexing_errors():  # the exact counter comes with the model
        counter, counter_kind = await run.indexing.token_counter()
    chunks = await to_thread.run_sync(
        partial(
            pipeline.chunk,
            extracted,
            document_id=claim.document_id,
            options=source.options,
            counter=counter,
        )
    )
    chunk_ms = _millis(started)

    started = time.perf_counter()
    async with run.held_transaction(JobStage.CHUNKING) as session:
        await ChunkRepository(session).replace(
            organization_id=claim.organization_id,
            knowledge_base_id=source.knowledge_base_id,
            document_id=claim.document_id,
            embedding_profile=source.options.embedding_profile,
            chunks=chunks,
        )
        await session.execute(
            update(Document)
            .where(
                Document.id == claim.document_id,
                Document.organization_id == claim.organization_id,
            )
            .values(
                page_count=extracted.document.page_count,
                chunk_count=len(chunks),
                embedding_profile=source.options.embedding_profile,
            )
        )
    store_ms = _millis(started)

    started = time.perf_counter()
    points = await _embed(run, chunks, source.knowledge_base_id)
    embed_ms = _millis(started)

    # Stage INDEXING: upsert (same ids replace), then drop points beyond the new last chunk
    # (the document shrank, or an earlier attempt stopped half way).
    started = time.perf_counter()
    await run.heartbeat(JobStage.INDEXING)
    indexing = run.indexing
    scope = TenantScope(claim.organization_id, document_ids=(claim.document_id,))
    with _indexing_errors():
        profile = indexing.registry.require(source.options.embedding_profile)
        await indexing.index.upsert(profile, points)
        await indexing.index.delete_from(profile, scope, first_chunk_index=len(chunks))
    index_ms = _millis(started)

    tokens = [c.token_count for c in chunks]
    # Finalize, only while the job is still ours: chunks marked indexed, usage recorded.
    # run_job then marks the job SUCCEEDED and the document READY.
    async with run.held_transaction(JobStage.INDEXING) as session:
        # Each chunk: indexed now, with its BM25 term ids (per-scope IDF, ADR-033). Bulk
        # update by primary key; the ids are this document's (derived from its id).
        indexed_at = datetime.now(UTC)
        await session.execute(
            update(DocumentChunk),
            [
                {
                    "id": point.id,
                    "indexed_at": indexed_at,
                    "sparse_term_ids": list(point.sparse.indices) if point.sparse else [],
                }
                for point in points
            ],
        )
        session.add(
            usage_event(
                PriceTable.from_settings(run.config.pricing),
                event_type=UsageEventType.DOC_EMBEDDING,
                organization_id=claim.organization_id,
                user_id=source.uploaded_by_user_id,
                provider=profile.provider,
                model=indexing.embedder.model,
                input_tokens=sum(tokens),
                latency_ms=embed_ms,
                document_id=claim.document_id,
            )
        )

    metrics: dict[str, Any] = {
        **extracted.metrics,
        "chunks": len(chunks),
        "tokens_total": sum(tokens),
        "tokens_max": max(tokens, default=0),
        "token_counter": counter_kind,
        "embedding_profile": profile.name,
        "points": len(points),
        "duration_ms": {
            "extract": extract_ms,
            "chunk": chunk_ms,
            "store": store_ms,
            "embed": embed_ms,
            "index": index_ms,
        },
    }
    logger.info(
        "document.indexed",
        document_id=str(claim.document_id),
        chunks=len(chunks),
        duration_ms=extract_ms + chunk_ms + store_ms + embed_ms + index_ms,
    )
    return metrics


@shared_task(bind=True, name=INGEST_TASK)
def ingest_document(self: Task[Any, Any], job_id: str) -> str:
    return execute_job_task(self, job_id, _ingest)


# --- delete (TASK-05.05) ----------------------------------------------------------------------


async def _delete_document(run: JobRun) -> None:
    """Remove a DELETING document: its stored file, then its rows. Every step is idempotent,
    so a retry after a crash simply repeats what is left.

    Order matters: rows last. Until they are gone the document is still DELETING (invisible),
    and the job can be retried; deleting the rows first would lose track of the file and
    of the vectors. The vectors go first of all, so no search can return the document."""
    claim = run.claim
    async with run.session_factory() as session:
        document = await session.scalar(
            select(Document).where(
                Document.id == claim.document_id,
                Document.organization_id == claim.organization_id,
            )
        )
        if document is None:  # already gone (the job would have gone with it)
            run.mark_removed_with_document()
            return
        storage_key, knowledge_base_id = document.storage_key, document.knowledge_base_id
        # Every profile the document has vectors under (one, or two during a reindex).
        profiles = set(
            await session.scalars(
                select(DocumentChunk.embedding_profile)
                .where(
                    DocumentChunk.document_id == claim.document_id,
                    DocumentChunk.organization_id == claim.organization_id,
                )
                .distinct()
            )
        )
        if document.embedding_profile:
            profiles.add(document.embedding_profile)
        await session.commit()
    scope = TenantScope(claim.organization_id, document_ids=(claim.document_id,))
    for profile_name in sorted(profiles):
        with _indexing_errors():  # an old profile's collection may be gone: nothing to do
            await run.indexing.index.delete(profile_name, scope)
    try:
        await run.storage.delete(storage_key)  # a missing file is fine (idempotent)
    except StorageUnavailableError as exc:
        raise TransientError("STORAGE_UNAVAILABLE", "File storage is unavailable.") from exc
    async with run.session_factory() as session:
        jobs = JobRepository(session)
        removed = await jobs.delete_document_if_held(
            claim.job_id, claim.attempt, claim.organization_id, claim.document_id
        )
        if not removed:  # no longer our job: write nothing
            await session.rollback()
            raise JobLostError(str(claim.job_id))
        # Its knowledge base, if deleted and now empty, goes too.
        await jobs.delete_empty_deleted_knowledge_bases(
            organization_id=claim.organization_id, knowledge_base_id=knowledge_base_id
        )
        await session.commit()
    logger.info("document.deleted", document_id=str(claim.document_id))
    run.mark_removed_with_document()


@shared_task(bind=True, name=DELETE_TASK)
def delete_document(self: Task[Any, Any], job_id: str) -> str:
    return execute_job_task(self, job_id, _delete_document)


# --- reconciler (beat) --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    recovered_for_retry: int
    failed_lease_expired: int
    reenqueued: int
    enqueue_failures: int
    knowledge_bases_removed: int = 0


async def reconcile(context: WorkerContext, queue: JobQueue) -> ReconcileReport:
    """Recover jobs whose worker died, and re-enqueue jobs whose message was lost.
    Idempotent: running it again right away finds nothing more to do."""
    worker = context.settings.worker
    async with context.session_factory() as session:
        recovered = await JobService(
            session, lease_seconds=worker.job_lease_seconds
        ).recover_expired_leases(limit=worker.reconcile_batch_size)
    async with context.session_factory() as session:
        stale = await JobService(
            session, lease_seconds=worker.job_lease_seconds
        ).take_stale_for_enqueue(
            queued_after_seconds=worker.stale_queued_after_seconds,
            retrying_after_seconds=worker.stale_retrying_after_seconds,
            limit=worker.reconcile_batch_size,
        )
    async with context.session_factory() as session:
        # Deleted knowledge bases whose last document is gone (or that were empty).
        removed_kbs = await JobRepository(session).delete_empty_deleted_knowledge_bases(
            limit=worker.reconcile_batch_size
        )
        await session.commit()
    # A job recovered from an expired lease is enqueued at once (no need to wait).
    to_enqueue: dict[uuid.UUID, JobType] = {
        job.id: job.job_type for job in recovered if job.status is JobStatus.RETRYING
    }
    to_enqueue.update({job.id: job.job_type for job in stale})
    failures = 0
    for job_id, job_type in to_enqueue.items():
        if not await to_thread.run_sync(queue.enqueue, job_id, job_type):
            failures += 1
    report = ReconcileReport(
        recovered_for_retry=sum(job.status is JobStatus.RETRYING for job in recovered),
        failed_lease_expired=sum(job.status is JobStatus.FAILED for job in recovered),
        reenqueued=len(to_enqueue) - failures,
        enqueue_failures=failures,
        knowledge_bases_removed=removed_kbs,
    )
    logger.info("reconcile.done", **asdict(report))
    return report


@shared_task(bind=True, name=RECONCILE_TASK)
def reconcile_jobs(self: Task[Any, Any]) -> dict[str, int]:
    return asdict(run_async(reconcile, CeleryJobQueue(self.app)))


# --- index consistency (TASK-07.06) -----------------------------------------------------------


async def _reconcile_index(context: WorkerContext, queue: JobQueue) -> IndexReport:
    worker = context.settings.worker
    return await reconcile_index(
        context.session_factory,
        context.indexing,
        queue,
        max_organizations=worker.index_reconcile_max_organizations,
    )


@shared_task(bind=True, name=INDEX_RECONCILE_TASK)
def reconcile_index_task(self: Task[Any, Any]) -> dict[str, int]:
    return asdict(run_async(_reconcile_index, CeleryJobQueue(self.app)))
