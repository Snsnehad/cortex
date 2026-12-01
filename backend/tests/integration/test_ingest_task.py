"""The ingest task: extract → clean → chunk → store, fenced and idempotent (TASK-06.06).

Runs the task's work directly through run_job (no worker container) with local storage in
the test's temp directory, like the delete task's tests.
"""

import asyncio
import hashlib
import io
import itertools
import uuid
from collections.abc import AsyncGenerator, Iterator
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.tenancy import OrgContext
from app.models import (
    Document,
    DocumentChunk,
    DocumentStatus,
    JobStatus,
    KnowledgeBase,
    OrgRole,
    ProcessingJob,
    UsageEvent,
    UsageEventType,
)
from app.rag.embeddings import EmbeddingRequestError, EmbeddingUnavailableError
from app.rag.embeddings.local import FastEmbedProvider
from app.rag.embeddings.sparse import FakeSparseEncoder
from app.rag.index.services import IndexingServices
from app.rag.index.vector_index import TenantScope, VectorIndex
from app.repositories.jobs import JobRepository
from app.services.documents import DocumentService
from app.storage import StorageUnavailableError
from app.storage.local import LocalStorage
from app.uploads import DetectedType, ReceivedFile
from app.uploads.detect import MARKDOWN_MIME, PDF_MIME, TEXT_MIME
from app.workers.base import JobLostError, JobRun, Outcome, run_job
from app.workers.tasks import FILE_CHANGED, FILE_MISSING, _ingest
from tests.integration.api_helpers import team
from tests.integration.factories import create_kb
from tests.unit.test_pdf_parser import make_pdf

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]
NL = chr(10)
MODEL = "BAAI/bge-small-en-v1.5"
MODEL_CACHE = str(Path(__file__).resolve().parents[3] / "model_cache")


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path / "storage")


@pytest.fixture
async def world(session_factory: Factory) -> dict[str, Any]:
    t = await team(session_factory)
    t["kb"] = await create_kb(session_factory, t["org"], name="Handbook")
    t["ctx"] = OrgContext(organization_id=t["org"].id, user=t["owner"], role=OrgRole.OWNER)
    return t


async def add(
    factory: Factory,
    storage: LocalStorage,
    world: dict[str, Any],
    content: bytes,
    mime: str = TEXT_MIME,
    kind: str = "text",
) -> tuple[Document, uuid.UUID]:
    upload = ReceivedFile(
        filename="file",
        declared_content_type=mime,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        file=io.BytesIO(content),
    )
    async with factory() as session:
        added = await DocumentService(session, storage).add(
            world["ctx"], world["kb"].id, upload, DetectedType(mime, kind)
        )
    return added.document, added.job.id


CURRENT: dict[str, IndexingServices] = {}


@pytest.fixture(autouse=True)
def _use_indexing(indexing: IndexingServices) -> Iterator[None]:
    CURRENT["indexing"] = indexing
    yield
    CURRENT.clear()


async def ingest(factory: Factory, storage: Any, job_id: uuid.UUID, settings: Settings) -> Any:
    return await run_job(
        job_id,
        _ingest,
        factory=factory,
        settings=settings.worker,
        storage=storage,
        config=settings,
        indexing=CURRENT["indexing"],
    )


async def state(
    factory: Factory, document: Document, job_id: uuid.UUID
) -> tuple[Document, ProcessingJob, list[DocumentChunk]]:
    async with factory() as session:
        fresh = await session.get(Document, document.id, populate_existing=True)
        job = await session.get(ProcessingJob, job_id, populate_existing=True)
        chunks = list(
            await session.scalars(
                select(DocumentChunk)
                .where(DocumentChunk.document_id == document.id)
                .order_by(DocumentChunk.chunk_index)
            )
        )
    assert fresh is not None
    assert job is not None
    return fresh, job, chunks


async def points_of(document: Document) -> int:
    indexing = CURRENT["indexing"]
    scope = TenantScope(document.organization_id, document_ids=(document.id,))
    return await indexing.index.count(indexing.registry.active, scope)


async def usage_of(factory: Factory, document: Document) -> list[UsageEvent]:
    async with factory() as session:
        return list(
            await session.scalars(select(UsageEvent).where(UsageEvent.document_id == document.id))
        )


async def set_chunk_size(factory: Factory, world: dict[str, Any], size: int, overlap: int) -> None:
    async with factory() as session:
        await session.execute(
            update(KnowledgeBase)
            .where(KnowledgeBase.id == world["kb"].id)
            .values(chunk_size_tokens=size, chunk_overlap_tokens=overlap)
        )
        await session.commit()


TOPICS = ["vacation", "payroll", "travel", "security", "hiring", "training", "remote", "equipment"]


def page_lines(page: int, sentences: int = 12) -> list[tuple[int, int, str]]:
    """Lines that differ in words from page to page (lines differing only in digits would
    rightly be taken for a running header and removed by the cleaner)."""
    return [
        (72, 720 - 20 * i, f"Page {page} {TOPICS[(page * 3 + i) % len(TOPICS)]} rule {i} applies.")
        for i in range(sentences)
    ]


# --- the happy path -------------------------------------------------------------------------


async def test_a_pdf_becomes_chunks_with_correct_pages(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    await set_chunk_size(session_factory, world, 64, 0)
    pdf = make_pdf([page_lines(1), page_lines(2), page_lines(3)])
    document, job_id = await add(session_factory, storage, world, pdf, PDF_MIME, "pdf")

    result = await ingest(session_factory, storage, job_id, test_settings)

    assert result.outcome is Outcome.SUCCEEDED
    fresh, job, chunks = await state(session_factory, document, job_id)
    assert (fresh.status, fresh.page_count, fresh.chunk_count) == (
        DocumentStatus.READY,
        3,
        len(chunks),
    )
    assert fresh.embedding_profile == world["kb"].embedding_profile
    assert len(chunks) > 3
    for c in chunks:
        assert c.page_start is not None
        assert c.page_end is not None
        mentioned = {p for p in (1, 2, 3) if f"Page {p} " in c.text}
        assert mentioned <= set(range(c.page_start, c.page_end + 1))
        assert (c.organization_id, c.knowledge_base_id) == (world["org"].id, world["kb"].id)
        assert 0 < c.token_count <= 64
    assert {c.page_start for c in chunks} == {1, 2, 3}
    assert (job.status, job.stage) == (JobStatus.SUCCEEDED, None)
    assert job.metrics is not None
    assert job.metrics["chunks"] == len(chunks)
    assert job.metrics["page_count"] == 3
    assert job.metrics["token_counter"] == "approximate"  # the fake model has no tokenizer
    assert set(job.metrics["duration_ms"]) == {"extract", "chunk", "store", "embed", "index"}
    # Embedded and indexed: one point per chunk, every chunk marked, usage recorded.
    assert job.metrics["points"] == len(chunks)
    assert all(c.indexed_at is not None for c in chunks)
    # Each chunk keeps its BM25 term ids, the same as in its sparse vector (ADR-033).
    fake = FakeSparseEncoder()
    assert [c.sparse_term_ids for c in chunks] == [
        list(fake.vector(c.text, query=False).indices) for c in chunks
    ]
    assert all(c.sparse_term_ids for c in chunks)
    assert await points_of(document) == len(chunks)
    [usage] = await usage_of(session_factory, document)
    assert (usage.event_type, usage.provider, usage.model) == (
        UsageEventType.DOC_EMBEDDING,
        "fastembed",
        "fake-hashing",
    )
    assert usage.input_tokens == sum(c.token_count for c in chunks)
    assert usage.cost_usd == Decimal("0.000000")  # a local model is free (TASK-10.06)
    assert usage.organization_id == world["org"].id
    assert usage.user_id == world["owner"].id  # who uploaded it


async def test_markdown_sections_become_section_paths(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    content = NL.join(
        ["# Benefits", "", "## Vacation", "", "Twenty five days.", "", "# Pay", "", "Monthly."]
    )
    document, job_id = await add(
        session_factory, storage, world, content.encode(), MARKDOWN_MIME, "text"
    )

    await ingest(session_factory, storage, job_id, test_settings)

    _, _, chunks = await state(session_factory, document, job_id)
    assert [(c.section_path, c.page_start) for c in chunks] == [
        ("Benefits", None),
        ("Benefits > Vacation", None),
        ("Pay", None),
    ]
    assert "Twenty five days." in chunks[1].text


async def test_metrics_hold_counts_never_text(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    document, job_id = await add(session_factory, storage, world, b"Secret salary figures.\n")
    await ingest(session_factory, storage, job_id, test_settings)
    _, job, _ = await state(session_factory, document, job_id)
    assert "salary" not in str(job.metrics)


# --- idempotency ----------------------------------------------------------------------------


async def test_reprocessing_replaces_the_chunks_instead_of_adding(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    content = (" ".join(f"Sentence number {i} is here." for i in range(200))).encode()
    await set_chunk_size(session_factory, world, 64, 8)
    document, job_id = await add(session_factory, storage, world, content)
    await ingest(session_factory, storage, job_id, test_settings)
    _, _, first = await state(session_factory, document, job_id)
    assert all(b.char_start < a.char_end for a, b in itertools.pairwise(first))  # overlap 8

    # Same settings: same chunks and ids. Larger chunks: fewer, and the old ones are gone.
    await set_chunk_size(session_factory, world, 256, 0)
    async with session_factory() as session:
        again = await DocumentService(session, storage).reprocess(world["ctx"], document.id)
    await ingest(session_factory, storage, again.job.id, test_settings)

    fresh, _, second = await state(session_factory, document, again.job.id)
    assert 0 < len(second) < len(first)
    assert fresh.chunk_count == len(second)
    assert await points_of(document) == len(second)  # the extra old points are gone
    assert len(await usage_of(session_factory, document)) == 2  # one per successful run
    assert [c.chunk_index for c in second] == list(range(len(second)))
    assert second[0].id == first[0].id  # deterministic ids: index 0 is overwritten


async def test_running_the_same_job_twice_after_a_lost_lease_gives_the_same_chunks(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    """At-least-once delivery: a second run (after the first worker's lease expired) must
    produce exactly the same rows, not duplicates."""
    content = (" ".join(f"Line {i} of the policy." for i in range(120))).encode()
    await set_chunk_size(session_factory, world, 64, 0)
    document, job_id = await add(session_factory, storage, world, content)
    await ingest(session_factory, storage, job_id, test_settings)
    _, _, first = await state(session_factory, document, job_id)
    async with session_factory() as session:  # as if the success was never recorded
        await session.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .values(status=JobStatus.RETRYING)
        )
        await session.commit()

    await ingest(session_factory, storage, job_id, test_settings)

    _, _, second = await state(session_factory, document, job_id)
    assert [(c.id, c.content_hash) for c in second] == [(c.id, c.content_hash) for c in first]
    assert await points_of(document) == len(second)  # same ids: replaced, not duplicated


async def test_chunks_never_exceed_what_the_model_reads(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    """The KB asks for 512-token chunks, the model reads 64: the model's limit wins."""
    await set_chunk_size(session_factory, world, 512, 0)
    small_model = test_settings.model_copy(
        update={"embeddings": test_settings.embeddings.model_copy(update={"max_input_tokens": 64})}
    )
    content = (" ".join(f"Rule {i} is binding." for i in range(200))).encode()
    document, job_id = await add(session_factory, storage, world, content)

    await ingest(session_factory, storage, job_id, small_model)

    _, _, chunks = await state(session_factory, document, job_id)
    assert len(chunks) > 1
    assert max(c.token_count for c in chunks) <= 62


# --- permanent failures ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "mime", "kind", "code"),
    [
        (b"%PDF-1.7 this is not really a pdf", PDF_MIME, "pdf", "PDF_INVALID"),
        (b"caf\xe9 is Latin-1\n", TEXT_MIME, "text", "TEXT_INVALID"),
        (b"\x00\x00 \n", TEXT_MIME, "text", "EXTRACTION_EMPTY"),  # NULs are cleaned away
        (b"   \n\n\t\n", TEXT_MIME, "text", "EXTRACTION_EMPTY"),
        (b"PK\x03\x04 not a zip", "application/zip", "zip", "UNSUPPORTED_FILE_TYPE"),
    ],
)
async def test_unusable_files_fail_at_once_with_their_code(
    session_factory: Factory,
    storage: LocalStorage,
    world: dict[str, Any],
    test_settings: Settings,
    content: bytes,
    mime: str,
    kind: str,
    code: str,
) -> None:
    document, job_id = await add(session_factory, storage, world, content, mime, kind)

    result = await ingest(session_factory, storage, job_id, test_settings)

    assert (result.outcome, result.error_code) == (Outcome.FAILED, code)
    fresh, job, chunks = await state(session_factory, document, job_id)
    assert (fresh.status, fresh.error_code, job.attempts) == (DocumentStatus.FAILED, code, 1)
    assert chunks == []


async def test_a_missing_file_fails_permanently(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    document, job_id = await add(session_factory, storage, world, b"here today\n")
    storage.path_for(document.storage_key).unlink()

    result = await ingest(session_factory, storage, job_id, test_settings)

    assert (result.outcome, result.error_code) == (Outcome.FAILED, FILE_MISSING)


@pytest.mark.parametrize("replacement", [b"different words\n", b"x" * (26 * 1024 * 1024)])
async def test_a_file_changed_after_upload_is_refused(
    session_factory: Factory,
    storage: LocalStorage,
    world: dict[str, Any],
    test_settings: Settings,
    replacement: bytes,
) -> None:
    document, job_id = await add(session_factory, storage, world, b"original words\n")
    storage.path_for(document.storage_key).write_bytes(replacement)

    result = await ingest(session_factory, storage, job_id, test_settings)

    assert (result.outcome, result.error_code) == (Outcome.FAILED, FILE_CHANGED)
    _, _, chunks = await state(session_factory, document, job_id)
    assert chunks == []


MIB = 1024 * 1024


class EndlessStorage(LocalStorage):
    """A stored object that never ends (e.g. a misbehaving backend). Gives up after 64 MiB
    so that a reader that does not stop fails the test quickly instead of filling a disk."""

    served = 0

    async def iter_chunks(self, key: str, *, chunk_size: int = MIB) -> AsyncGenerator[bytes]:
        while self.served < 64:
            self.served += 1
            await asyncio.sleep(0)
            yield b"x" * MIB


async def test_reading_stops_at_the_upload_limit(
    session_factory: Factory, tmp_path: Path, world: dict[str, Any], test_settings: Settings
) -> None:
    storage = EndlessStorage(tmp_path / "storage")
    _, job_id = await add(session_factory, storage, world, b"short.")

    result = await asyncio.wait_for(ingest(session_factory, storage, job_id, test_settings), 60)

    assert (result.outcome, result.error_code) == (Outcome.FAILED, FILE_CHANGED)
    limit_mib = test_settings.storage.max_upload_bytes // MIB
    assert storage.served <= limit_mib + 1  # stopped at the limit, did not read on


@pytest.mark.parametrize(
    ("limits", "pages", "code"),
    [
        ({"max_pages": 2}, 3, "TOO_MANY_PAGES"),
        ({"max_characters": 1000}, 3, "TEXT_TOO_LONG"),
        # A deadline already past (model_copy skips validation): proves the setting is used
        # without a slow test or the coarse Windows clock.
        ({"max_extraction_seconds": -1}, 1, "EXTRACTION_TIMEOUT"),
    ],
)
async def test_the_configured_limits_apply(
    session_factory: Factory,
    storage: LocalStorage,
    world: dict[str, Any],
    test_settings: Settings,
    limits: dict[str, int],
    pages: int,
    code: str,
) -> None:
    limited = test_settings.model_copy(
        update={"ingestion": test_settings.ingestion.model_copy(update=limits)}
    )
    pdf = make_pdf([page_lines(n + 1) for n in range(pages)])
    document, job_id = await add(session_factory, storage, world, pdf, PDF_MIME, "pdf")

    result = await ingest(session_factory, storage, job_id, limited)

    assert (result.outcome, result.error_code) == (Outcome.FAILED, code)
    fresh, job, chunks = await state(session_factory, document, job_id)
    assert (fresh.status, job.attempts, chunks) == (DocumentStatus.FAILED, 1, [])
    assert "Split it into smaller documents" in (fresh.error_message or "")


async def test_a_knowledge_base_pinned_to_another_profile_is_not_indexed(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    """After a model change the old knowledge bases keep their profile: their documents
    are refused (reindex first) instead of mixing vectors of two models."""
    async with session_factory() as session:
        await session.execute(
            update(KnowledgeBase)
            .where(KnowledgeBase.id == world["kb"].id)
            .values(embedding_profile="old-model__768__v1")
        )
        await session.commit()
    document, job_id = await add(session_factory, storage, world, b"Some text.")

    result = await ingest(session_factory, storage, job_id, test_settings)

    assert (result.outcome, result.error_code) == (Outcome.FAILED, "EMBEDDING_PROFILE_MISMATCH")
    fresh, job, chunks = await state(session_factory, document, job_id)
    assert (fresh.status, job.attempts, chunks) == (DocumentStatus.FAILED, 1, [])
    assert "old-model__768__v1" in (fresh.error_message or "")


# --- transient failures ---------------------------------------------------------------------


class UnavailableStorage(LocalStorage):
    async def iter_chunks(self, key: str, *, chunk_size: int = 1024) -> AsyncGenerator[bytes]:
        if key:  # always: the storage is down
            raise StorageUnavailableError()
        yield b""


async def test_unavailable_storage_is_retried(
    session_factory: Factory, tmp_path: Path, world: dict[str, Any], test_settings: Settings
) -> None:
    storage = UnavailableStorage(tmp_path / "storage")
    document, job_id = await add(session_factory, storage, world, b"retry me\n")

    result = await ingest(session_factory, storage, job_id, test_settings)

    assert (result.outcome, result.error_code) == (Outcome.RETRY, "STORAGE_UNAVAILABLE")
    fresh, job, _ = await state(session_factory, document, job_id)
    assert (fresh.status, job.status) == (DocumentStatus.PROCESSING, JobStatus.RETRYING)


class BrokenEmbedder:
    """Fails the way a provider does: temporarily or for good."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.model = "broken"
        self.dimensions = 384

    async def embed_documents(self, texts: Any) -> Any:
        raise self.error

    async def embed_query(self, text: str) -> Any:
        raise self.error

    async def aclose(self) -> None:
        return None


@pytest.mark.parametrize(
    ("error", "outcome", "code", "status"),
    [
        (
            EmbeddingUnavailableError("busy"),
            Outcome.RETRY,
            "EMBEDDING_UNAVAILABLE",
            DocumentStatus.PROCESSING,
        ),
        (
            EmbeddingRequestError("The embedding service refused the request (HTTP 401)."),
            Outcome.FAILED,
            "EMBEDDING_FAILED",
            DocumentStatus.FAILED,
        ),
    ],
)
async def test_embedding_failures_are_retried_or_final(
    session_factory: Factory,
    storage: LocalStorage,
    world: dict[str, Any],
    test_settings: Settings,
    error: Exception,
    outcome: Outcome,
    code: str,
    status: DocumentStatus,
) -> None:
    CURRENT["indexing"] = replace(CURRENT["indexing"], embedder=BrokenEmbedder(error))
    document, job_id = await add(session_factory, storage, world, b"Text to embed.")

    result = await ingest(session_factory, storage, job_id, test_settings)

    assert (result.outcome, result.error_code) == (outcome, code)
    fresh, _, chunks = await state(session_factory, document, job_id)
    assert fresh.status is status
    assert all(c.indexed_at is None for c in chunks)
    assert await points_of(document) == 0
    assert await usage_of(session_factory, document) == []


async def test_an_unreachable_vector_index_is_retried(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    down = VectorIndex.create(test_settings, transport=httpx.MockTransport(refused))
    CURRENT["indexing"] = replace(CURRENT["indexing"], index=down)
    document, job_id = await add(session_factory, storage, world, b"Text to index.")
    try:
        result = await ingest(session_factory, storage, job_id, test_settings)
    finally:
        await down.aclose()

    assert (result.outcome, result.error_code) == (Outcome.RETRY, "INDEX_UNAVAILABLE")
    fresh, _, chunks = await state(session_factory, document, job_id)
    assert fresh.status is DocumentStatus.PROCESSING
    assert all(c.indexed_at is None for c in chunks)


async def test_the_exact_tokenizer_is_used_with_the_local_model(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    """The real bge-small: chunk sizes in its own tokens, never over the budget."""
    local = FastEmbedProvider(MODEL, 384, cache_dir=MODEL_CACHE, batch_size=8)
    CURRENT["indexing"] = replace(CURRENT["indexing"], embedder=local)
    await set_chunk_size(session_factory, world, 64, 0)
    content = " ".join(
        f"Arbeitnehmerüberlassung clause {i} governs internationalization." for i in range(40)
    )
    document, job_id = await add(session_factory, storage, world, content.encode())

    result = await ingest(session_factory, storage, job_id, test_settings)

    assert result.outcome is Outcome.SUCCEEDED
    _, job, chunks = await state(session_factory, document, job_id)
    assert job.metrics is not None
    assert job.metrics["token_counter"] == "exact"
    counter = await local.token_counter()
    assert all(c.token_count == counter.count(c.text) <= 64 for c in chunks)
    assert await points_of(document) == len(chunks)
    [usage] = await usage_of(session_factory, document)
    assert usage.model == MODEL


# --- fencing --------------------------------------------------------------------------------


async def test_a_document_deleted_during_processing_gets_no_chunks(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    """The delete request cancels the job while the worker is busy; the worker's final write
    is refused and nothing is stored."""
    document, job_id = await add(session_factory, storage, world, b"Short lived text.\n")
    real_ingest = _ingest

    async def delete_midway(run: JobRun) -> Any:
        original = run.heartbeat

        async def heartbeat(stage: Any = None) -> None:
            await original(stage)
            if str(stage) == "CHUNKING":  # after extraction, before the store
                async with session_factory() as session:
                    await DocumentService(session, storage).delete(world["ctx"], document.id)

        run.heartbeat = heartbeat  # type: ignore[method-assign]
        return await real_ingest(run)

    result = await run_job(
        job_id,
        delete_midway,
        factory=session_factory,
        settings=test_settings.worker,
        storage=storage,
        config=test_settings,
        indexing=CURRENT["indexing"],
    )

    assert result.outcome is Outcome.LOST
    fresh, job, chunks = await state(session_factory, document, job_id)
    assert (fresh.status, job.status, chunks) == (DocumentStatus.DELETING, JobStatus.CANCELLED, [])


async def test_a_job_lost_before_finalizing_marks_nothing(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    """The job is cancelled after the points were written: chunks stay unmarked, no usage
    is recorded, and the job is LOST (the next attempt, or the delete, cleans up)."""
    document, job_id = await add(session_factory, storage, world, b"Lost at the end.")
    real_ingest = _ingest

    async def cancel_while_indexing(run: JobRun) -> Any:
        original = run.heartbeat

        async def heartbeat(stage: Any = None) -> None:
            await original(stage)
            if str(stage) == "INDEXING":
                async with session_factory() as session:
                    await JobRepository(session).cancel_active(job_id)
                    await session.commit()

        run.heartbeat = heartbeat  # type: ignore[method-assign]
        return await real_ingest(run)

    result = await run_job(
        job_id,
        cancel_while_indexing,
        factory=session_factory,
        settings=test_settings.worker,
        storage=storage,
        config=test_settings,
        indexing=CURRENT["indexing"],
    )

    assert result.outcome is Outcome.LOST
    _, job, chunks = await state(session_factory, document, job_id)
    assert job.status is JobStatus.CANCELLED
    assert chunks
    assert all(c.indexed_at is None for c in chunks)
    assert await usage_of(session_factory, document) == []


async def test_the_held_transaction_locks_the_job_until_it_commits(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    """While the chunks are being stored, a cancel (document delete) must wait: otherwise it
    could slip in between the fence check and the commit."""
    _, job_id = await add(session_factory, storage, world, b"locked\n")
    seen: list[str] = []

    async def work(run: JobRun) -> None:
        async with run.held_transaction() as _session, session_factory() as other:
            await other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            try:
                await JobRepository(other).cancel_active(job_id)
            except DBAPIError:
                seen.append("blocked")
            await other.rollback()
        async with session_factory() as other:
            cancelled = await JobRepository(other).cancel_active(job_id)
            await other.commit()
            seen.append("cancelled" if cancelled else "not cancelled")

    await run_job(job_id, work, factory=session_factory, settings=test_settings.worker)

    assert seen == ["blocked", "cancelled"]


async def test_the_held_transaction_writes_nothing_for_a_lost_job(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    document, job_id = await add(session_factory, storage, world, b"lost\n")

    async def work(run: JobRun) -> None:
        async with session_factory() as session:
            await JobRepository(session).cancel_active(job_id)
            await session.commit()
        with pytest.raises(JobLostError):
            async with run.held_transaction() as session:
                await session.execute(
                    update(Document).where(Document.id == document.id).values(chunk_count=99)
                )
        raise JobLostError(str(job_id))

    result = await run_job(job_id, work, factory=session_factory, settings=test_settings.worker)

    assert result.outcome is Outcome.LOST
    fresh, _, _ = await state(session_factory, document, job_id)
    assert fresh.chunk_count == 0


async def test_concurrent_runs_of_one_job_store_one_set_of_chunks(
    session_factory: Factory, storage: LocalStorage, world: dict[str, Any], test_settings: Settings
) -> None:
    content = (" ".join(f"Clause {i} applies." for i in range(150))).encode()
    document, job_id = await add(session_factory, storage, world, content)

    results = await asyncio.gather(
        *(ingest(session_factory, storage, job_id, test_settings) for _ in range(3))
    )

    assert sorted(r.outcome.value for r in results).count("SUCCEEDED") == 1
    fresh, _, chunks = await state(session_factory, document, job_id)
    assert fresh.chunk_count == len(chunks) > 0
