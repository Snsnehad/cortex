"""The CPU-bound stages of ingestion (TASK-06.06): extract → clean → chunk.

Pure and synchronous: no database, no storage, no event loop. The ingest task
(``app.workers.tasks``) runs each stage in a worker thread, renews its lease between them,
and stores the result.

Parsers are chosen by the MIME type **detected from the file's bytes** at upload (never the
client's claim).
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO, Any

from app.rag.chunking.chunker import Chunk, chunk_document
from app.rag.chunking.tokens import TokenCounter
from app.rag.ingestion.clean import CleanedDocument, clean_document
from app.rag.ingestion.docx import DocxParser
from app.rag.ingestion.parsed import (
    ExtractionBudget,
    ExtractionError,
    ExtractionLimits,
    Parser,
)
from app.rag.ingestion.pdf import PdfParser
from app.rag.ingestion.text import MarkdownParser, PlainTextParser
from app.uploads.detect import DOCX_MIME, MARKDOWN_MIME, PDF_MIME, TEXT_MIME

UNSUPPORTED_FILE_TYPE = "UNSUPPORTED_FILE_TYPE"

PARSERS: dict[str, Callable[[ExtractionBudget], Parser]] = {
    PDF_MIME: PdfParser,
    DOCX_MIME: DocxParser,
    TEXT_MIME: PlainTextParser,
    MARKDOWN_MIME: MarkdownParser,
}


@dataclass(frozen=True, slots=True)
class ChunkingOptions:
    embedding_profile: str
    chunk_size_tokens: int
    chunk_overlap_tokens: int
    max_input_tokens: int


@dataclass(frozen=True, slots=True)
class Extracted:
    document: CleanedDocument
    # Counts only, never text: they go into the job's metrics.
    metrics: dict[str, Any]


def extract(file: IO[bytes], mime_type: str, limits: ExtractionLimits | None = None) -> Extracted:
    """Parse and clean, within ``limits`` (TASK-06.07). Raises ``ExtractionError`` for
    files that cannot be used, including ones over a limit."""
    budget = ExtractionBudget(limits)
    factory = PARSERS.get(mime_type)
    if factory is None:
        raise ExtractionError(UNSUPPORTED_FILE_TYPE, "This file type cannot be processed.")
    parsed = factory(budget).parse(file)
    cleaned = clean_document(parsed)
    budget.tick()  # cleaning counts towards the time limit too
    metrics: dict[str, Any] = {
        "page_count": parsed.page_count,
        "blocks": len(cleaned.blocks),
        "characters_extracted": parsed.text_length,
        "characters_cleaned": sum(len(block.text) for block in cleaned.blocks),
        "parse": dict(parsed.stats),
        "clean": dict(cleaned.stats),
    }
    return Extracted(cleaned, metrics)


def chunk(
    extracted: Extracted,
    *,
    document_id: uuid.UUID,
    options: ChunkingOptions,
    counter: TokenCounter,
) -> list[Chunk]:
    return chunk_document(
        extracted.document,
        document_id=document_id,
        embedding_profile=options.embedding_profile,
        chunk_size_tokens=options.chunk_size_tokens,
        chunk_overlap_tokens=options.chunk_overlap_tokens,
        max_input_tokens=options.max_input_tokens,
        counter=counter,
    )
