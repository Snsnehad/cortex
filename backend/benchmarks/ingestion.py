"""Ingestion benchmark (TASK-07.07): how fast documents go through the pipeline, stage by
stage, and how much memory that takes.

Measures the CPU-bound stages the worker runs for every document, on generated PDFs of a
few sizes: extract + clean, chunk (with the model's exact tokenizer), dense embedding (the
configured local model) and BM25. Database and Qdrant writes are not included: they are
small next to embedding (see docs/testing/ingestion-benchmark.md for an end-to-end time).

Run on the host, from ``backend/``::

    uv run python -m benchmarks.ingestion --sizes 5 20 50

Run in the worker image (the production-like setting; the script is piped in, the image
does not contain it)::

    docker compose -f infra/compose/docker-compose.yml --profile workers run --rm -T \\
        --no-deps worker python - --sizes 5 20 50 < backend/benchmarks/ingestion.py

Peak memory is the process's high-water mark (Linux ``VmHWM``; Windows peak working set),
read from the operating system, never sampled between calls. It only grows, so sizes are
run smallest first and each row shows the peak reached so far.
"""

import argparse
import asyncio
import io
import os
import platform
import random
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.config import get_settings
from app.rag.chunking.tokens import TokenCounter
from app.rag.embeddings import EmbeddingProvider, create_embedding_provider
from app.rag.embeddings.local import FastEmbedProvider
from app.rag.embeddings.sparse import SparseEncoder, create_sparse_encoder
from app.rag.ingestion import pipeline
from app.rag.ingestion.pipeline import ChunkingOptions
from app.uploads.detect import PDF_MIME

TOPICS = ["vacation", "payroll", "travel", "security", "hiring", "training", "remote", "budget"]
LINES_PER_PAGE = 45  # a dense page of running text, ~500 words


def make_pdf(pages: int, seed: int = 7) -> bytes:
    """A PDF of ``pages`` pages of varied running text (Helvetica 10)."""
    rng = random.Random(seed)
    writer = PdfWriter()
    font = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    for page_number in range(1, pages + 1):
        page = writer.add_blank_page(612, 792)
        lines = []
        for i in range(LINES_PER_PAGE):
            words = " ".join(rng.choice(TOPICS) for _ in range(6))
            text = f"Section {page_number}.{i}: the {words} policy applies to staff."
            lines.append(f"1 0 0 1 50 {760 - 16 * i} Tm ({text}) Tj")
        content = DecodedStreamObject()
        content.set_data(("BT /F1 10 Tf\n" + "\n".join(lines) + "\nET").encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(content)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def peak_memory_mib() -> float | None:
    """The process's peak resident memory so far, from the operating system (checked at
    run time, so one code path is type-checked on every platform)."""
    system = platform.system()
    if system == "Linux":
        with Path("/proc/self/status").open(encoding="ascii") as status:
            for line in status:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024
        return None
    if system == "Windows":
        return _windows_peak_working_set_mib()
    return None


def _windows_peak_working_set_mib() -> float:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):  # PROCESS_MEMORY_COUNTERS
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    windll: Any = getattr(ctypes, "windll")  # noqa: B009 (absent from Linux type stubs)
    get_current_process = windll.kernel32.GetCurrentProcess
    get_current_process.restype = wintypes.HANDLE  # a pseudo-handle is pointer-sized
    get_memory_info = windll.psapi.GetProcessMemoryInfo
    get_memory_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    get_memory_info.restype = wintypes.BOOL
    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    if not get_memory_info(get_current_process(), ctypes.byref(counters), counters.cb):
        raise OSError("GetProcessMemoryInfo failed")
    return int(counters.PeakWorkingSetSize) / 2**20


@dataclass(frozen=True, slots=True)
class Result:
    pages: int
    chunks: int
    tokens: int
    extract_s: float
    chunk_s: float
    embed_s: float
    sparse_s: float
    peak_mib: float | None

    @property
    def total_s(self) -> float:
        return self.extract_s + self.chunk_s + self.embed_s + self.sparse_s

    @property
    def pages_per_s(self) -> float:
        return self.pages / self.total_s if self.total_s else 0.0

    @property
    def chunks_per_s(self) -> float:
        return self.chunks / self.total_s if self.total_s else 0.0

    def row(self) -> str:
        peak = f"{self.peak_mib:.0f}" if self.peak_mib is not None else "n/a"
        return (
            f"| {self.pages} | {self.chunks} | {self.tokens} | {self.extract_s:.1f} | "
            f"{self.chunk_s:.1f} | {self.embed_s:.1f} | {self.sparse_s:.1f} | "
            f"{self.total_s:.1f} | {self.pages_per_s:.2f} | {self.chunks_per_s:.2f} | {peak} |"
        )


HEADER = (
    "| pages | chunks | tokens | extract s | chunk s | embed s | BM25 s | total s | "
    "pages/s | chunks/s | peak MiB |\n|---|---|---|---|---|---|---|---|---|---|---|"
)


async def run_one(
    pages: int,
    *,
    embedder: EmbeddingProvider,
    sparse: SparseEncoder,
    counter: TokenCounter,
    options: ChunkingOptions,
) -> Result:
    pdf = make_pdf(pages)
    started = time.perf_counter()
    extracted = pipeline.extract(io.BytesIO(pdf), PDF_MIME)
    extract_s = time.perf_counter() - started

    started = time.perf_counter()
    chunks = pipeline.chunk(extracted, document_id=uuid.uuid4(), options=options, counter=counter)
    chunk_s = time.perf_counter() - started

    texts = [c.text for c in chunks]
    started = time.perf_counter()
    await embedder.embed_documents(texts)
    embed_s = time.perf_counter() - started

    started = time.perf_counter()
    await sparse.encode_documents(texts)
    sparse_s = time.perf_counter() - started

    return Result(
        pages=pages,
        chunks=len(chunks),
        tokens=sum(c.token_count for c in chunks),
        extract_s=extract_s,
        chunk_s=chunk_s,
        embed_s=embed_s,
        sparse_s=sparse_s,
        peak_mib=peak_memory_mib(),
    )


async def main(sizes: list[int]) -> None:
    settings = get_settings()
    embeddings = settings.embeddings
    embedder = create_embedding_provider(embeddings)
    sparse = create_sparse_encoder(embeddings)
    options = ChunkingOptions(
        embedding_profile=embeddings.profile,
        chunk_size_tokens=settings.rag.chunk_size_tokens,
        chunk_overlap_tokens=settings.rag.chunk_overlap_tokens,
        max_input_tokens=embeddings.max_input_tokens,
    )
    print(
        f"Python {platform.python_version()} on {platform.system()} {platform.machine()}, "
        f"{os.cpu_count()} CPUs visible; model {embeddings.model} via {embeddings.provider}, "
        f"threads {embeddings.threads}, local batch {embeddings.local_batch_size}, "
        f"chunks {options.chunk_size_tokens}/{options.chunk_overlap_tokens} tokens"
    )
    print(f"start: peak {peak_memory_mib() or 0:.0f} MiB")
    started = time.perf_counter()
    if isinstance(embedder, FastEmbedProvider):
        counter: TokenCounter = await embedder.token_counter()  # loads the model
    else:
        from app.rag.chunking.tokens import ApproximateTokenCounter

        counter = ApproximateTokenCounter()
    await sparse.encode_query("warm up")  # loads BM25
    print(
        f"models loaded in {time.perf_counter() - started:.1f} s: "
        f"peak {peak_memory_mib() or 0:.0f} MiB\n"
    )
    print(HEADER)
    for pages in sorted(sizes):
        result = await run_one(
            pages, embedder=embedder, sparse=sparse, counter=counter, options=options
        )
        print(result.row(), flush=True)
    await embedder.aclose()
    await sparse.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--sizes", type=int, nargs="+", default=[5, 20, 50])
    asyncio.run(main(parser.parse_args().sizes))
