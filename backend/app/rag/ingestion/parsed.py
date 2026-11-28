"""What a parser produces, whatever the file type (TASK-06.01).

One shape serves both "pages" (PDF) and "sections" (DOCX, Markdown): an ordered list of text
blocks. A block carries its page number when the format has pages, and the heading path it
sits under when the format has headings. The chunker (TASK-06.05) needs exactly these two
things to give every chunk its ``page_start``/``page_end`` and ``section_path``.

Parsers are synchronous and CPU-bound: call them from a worker thread. They read a
seekable binary file and never hold more than the extracted text in memory.

Failures that retrying cannot fix raise ``ExtractionError(code, message)``; the pipeline
(TASK-06.06) records them as permanent job failures. Messages are shown to users and never
contain document text.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import IO, Protocol


class ExtractionError(Exception):
    """The file cannot be turned into text (permanent: retrying will not help)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class TextBlock:
    text: str
    page: int | None = None  # 1-based page number, for paged formats
    heading_path: tuple[str, ...] = ()  # e.g. ("Benefits", "Vacation"), for structured formats


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    blocks: list[TextBlock]
    page_count: int | None = None  # None for formats without pages
    # Counts for the job's metrics (never document text).
    stats: dict[str, int] = field(default_factory=dict)

    @property
    def text_length(self) -> int:
        return sum(len(block.text) for block in self.blocks)


TOO_MANY_PAGES = "TOO_MANY_PAGES"
TEXT_TOO_LONG = "TEXT_TOO_LONG"
EXTRACTION_TIMEOUT = "EXTRACTION_TIMEOUT"


@dataclass(frozen=True, slots=True)
class ExtractionLimits:
    max_pages: int | None = None
    max_characters: int | None = None
    max_seconds: float | None = None


class ExtractionBudget:
    """Limits checked *while* a document is extracted (TASK-06.07), so an oversized or
    pathological file is stopped early instead of using all memory or time.

    Parsers call ``pages(n)`` once they know the page count (before extracting any),
    ``text(n)`` for every piece of text they produce, and ``tick()`` between units of work
    (pages, paragraphs, lines). One budget serves one document: the clock starts when the
    budget is created, and the character count covers all stages that call ``text``."""

    def __init__(
        self, limits: ExtractionLimits | None = None, *, clock: Callable[[], float] | None = None
    ) -> None:
        self.limits = limits or ExtractionLimits()
        self._clock = clock or time.monotonic
        self._deadline = (
            self._clock() + self.limits.max_seconds if self.limits.max_seconds is not None else None
        )
        self.characters = 0

    def pages(self, count: int) -> None:
        limit = self.limits.max_pages
        if limit is not None and count > limit:
            raise ExtractionError(
                TOO_MANY_PAGES,
                f"This document has {count} pages; at most {limit} can be processed. "
                "Split it into smaller documents.",
            )

    def text(self, characters: int) -> None:
        self.characters += characters
        limit = self.limits.max_characters
        if limit is not None and self.characters > limit:
            raise ExtractionError(
                TEXT_TOO_LONG,
                f"This document contains more than {limit} characters of text. "
                "Split it into smaller documents.",
            )
        self.tick()

    def tick(self) -> None:
        if self._deadline is not None and self._clock() > self._deadline:
            raise ExtractionError(
                EXTRACTION_TIMEOUT,
                f"Reading this document took longer than {self.limits.max_seconds:g} seconds. "
                "Split it into smaller documents or simplify it.",
            )


class Parser(Protocol):
    def parse(self, file: IO[bytes]) -> ParsedDocument:
        """Extract text from ``file`` (seekable; read from the start). Raises
        ``ExtractionError`` for unusable files."""
        ...
