"""The ingestion benchmark keeps working (TASK-07.07): a tiny run with the fake models."""

import io

import pytest
from pypdf import PdfReader

from app.rag.chunking.tokens import ApproximateTokenCounter
from app.rag.embeddings import FakeEmbedder
from app.rag.embeddings.sparse import FakeSparseEncoder
from app.rag.ingestion.pipeline import ChunkingOptions
from benchmarks.ingestion import HEADER, Result, make_pdf, peak_memory_mib, run_one

pytestmark = pytest.mark.anyio


def test_the_generated_pdf_has_the_pages_asked_for() -> None:
    reader = PdfReader(io.BytesIO(make_pdf(3)))
    assert len(reader.pages) == 3
    assert "Section 2.0" in (reader.pages[1].extract_text() or "")
    assert make_pdf(2) == make_pdf(2)  # seeded: the same document every run


def test_peak_memory_is_read_from_the_operating_system() -> None:
    peak = peak_memory_mib()
    assert peak is not None
    assert peak > 10  # a Python process with the app imported


async def test_a_run_reports_every_stage() -> None:
    result = await run_one(
        2,
        embedder=FakeEmbedder(384),
        sparse=FakeSparseEncoder(),
        counter=ApproximateTokenCounter(),
        options=ChunkingOptions("p__384__v1", 128, 16, 512),
    )

    assert result.pages == 2
    assert result.chunks > 2
    assert result.tokens > result.chunks
    assert result.total_s == pytest.approx(
        result.extract_s + result.chunk_s + result.embed_s + result.sparse_s
    )
    assert result.chunks_per_s > 0
    assert result.row().count("|") == HEADER.splitlines()[0].count("|")


def test_rates_with_no_time_are_zero() -> None:
    result = Result(1, 1, 1, 0.0, 0.0, 0.0, 0.0, None)
    assert (result.pages_per_s, result.chunks_per_s) == (0.0, 0.0)
    assert result.row().endswith("| n/a |")
