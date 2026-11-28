"""Plain text and Markdown extraction (TASK-06.03).

Encoding: the same rule as upload intake (``app.uploads.detect.text_encoding``): UTF-16
when the file starts with its byte-order mark, otherwise UTF-8 (BOM optional). Files are
read line by line, so memory holds the extracted text but never a second copy of the file.

* **Plain text** (``text/plain``): one block, verbatim. A line starting with "#" is just text.
* **Markdown** (``text/markdown``):
  - ATX headings (``# Title`` … ``###### Title``; up to three leading spaces; a closing
    run of ``#`` removed) and setext headings (a line underlined with ``===`` for level 1
    or ``---`` for level 2) open a section: following text gets the ``heading_path``, and
    the heading line starts the section's text, as for Word documents.
  - Fenced code blocks (```` ``` ```` or ``~~~``, closed by a fence of the same character
    at least as long) are kept exactly as written, and nothing inside them is a heading.
  - ``---`` after a blank line is a thematic break, not a heading.
  - ``#hashtag`` (no space) and indented ``    # comment`` lines are not headings.

Errors: ``TEXT_INVALID`` (bytes that do not decode: intake prevents this for uploads),
``EXTRACTION_EMPTY`` (nothing but whitespace).
"""

import io
import re
from collections.abc import Iterator
from typing import IO

from app.rag.ingestion.parsed import ExtractionBudget, ExtractionError, ParsedDocument, TextBlock
from app.uploads.detect import text_encoding

TEXT_INVALID = "TEXT_INVALID"
EXTRACTION_EMPTY = "EXTRACTION_EMPTY"

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _lines(file: IO[bytes], budget: ExtractionBudget) -> Iterator[str]:
    """Decoded lines without their line endings (\\n, \\r\\n and \\r all accepted)."""
    file.seek(0)
    encoding = text_encoding(file.read(2))
    file.seek(0)
    reader = io.TextIOWrapper(file, encoding=encoding, errors="strict", newline=None)
    try:
        for line in reader:
            budget.text(len(line))
            yield line.rstrip("\n")
    except UnicodeDecodeError as exc:
        raise ExtractionError(TEXT_INVALID, "The text file is not valid UTF-8 or UTF-16.") from exc
    finally:
        reader.detach()  # leave the caller's file open


def _closes(fence: str, line: str) -> bool:
    """Whether ``line`` closes a code block opened by ``fence``: the same character, at
    least as many of them, and nothing else on the line (no info string)."""
    match = _FENCE.match(line)
    return bool(
        match
        and len(match.group(1)) >= len(fence)
        # Only the fence's own character may be on the line: this also rules out the other
        # fence character (~~~ cannot close ```), so no separate check is needed.
        and not line.strip().lstrip(fence[0])
    )


class PlainTextParser:
    def __init__(self, budget: ExtractionBudget | None = None) -> None:
        self._budget = budget or ExtractionBudget()

    def parse(self, file: IO[bytes]) -> ParsedDocument:
        text = "\n".join(_lines(file, self._budget)).strip("\n")
        if not text.strip():
            raise ExtractionError(EXTRACTION_EMPTY, "This text file is empty.")
        return ParsedDocument(blocks=[TextBlock(text=text)], stats={"lines": text.count("\n") + 1})


class _Sections:
    def __init__(self) -> None:
        self.blocks: list[TextBlock] = []
        self.headings = 0
        self._path: list[tuple[int, str]] = []
        self._lines: list[str] = []

    def heading(self, level: int, text: str) -> None:
        self._flush()
        self._path = [(lvl, t) for lvl, t in self._path if lvl < level] + [(level, text)]
        self._lines = [text]
        self.headings += 1

    def line(self, text: str) -> None:
        self._lines.append(text)

    def finish(self) -> list[TextBlock]:
        self._flush()
        return self.blocks

    def _flush(self) -> None:
        text = "\n".join(self._lines).strip("\n")
        if text.strip():
            path = tuple(t for _lvl, t in self._path)
            self.blocks.append(TextBlock(text=text, heading_path=path))
        self._lines = []


class MarkdownParser:
    def __init__(self, budget: ExtractionBudget | None = None) -> None:
        self._budget = budget or ExtractionBudget()

    def parse(self, file: IO[bytes]) -> ParsedDocument:
        sections = _Sections()
        fence: str | None = None  # the opening fence while inside a code block
        code_blocks = 0
        pending: str | None = None  # previous line, held back: it may be a setext heading
        for line in _lines(file, self._budget):
            if fence is not None:
                sections.line(line)
                if _closes(fence, line):
                    fence = None
                continue
            setext = _SETEXT.match(line)
            if setext and pending is not None and pending.strip():
                sections.heading(1 if setext.group(1)[0] == "=" else 2, pending.strip())
                pending = None
                continue
            if pending is not None:
                sections.line(pending)
                pending = None
            opening = _FENCE.match(line)
            if opening:
                fence = opening.group(1)
                code_blocks += 1
                sections.line(line)
                continue
            atx = _ATX.match(line)
            if atx and atx.group(2):
                sections.heading(len(atx.group(1)), atx.group(2).strip())
                continue
            pending = line
        if pending is not None:
            sections.line(pending)
        blocks = sections.finish()
        if not blocks:
            raise ExtractionError(EXTRACTION_EMPTY, "This text file is empty.")
        return ParsedDocument(
            blocks=blocks, stats={"headings": sections.headings, "code_blocks": code_blocks}
        )
