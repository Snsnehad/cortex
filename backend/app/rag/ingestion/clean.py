"""Text cleaning between parsing and chunking (TASK-06.04).

Every block goes through four stages, each recording an ``OffsetMap`` so any cleaned
position can be traced back to the original text (citations, highlighting):

1. **Characters**: line endings become ``\\n`` (``\\r\\n``, ``\\r``, form feed, vertical tab,
   Unicode line/paragraph separators); control and format characters disappear (NUL,
   zero-width spaces, soft hyphens, direction marks, BOMs …), tab and newline excepted.
   Repeated PDF page headers/footers are deleted here too (see below).
2. **NFKC**: compatibility forms become plain ones ("ﬁ" → "fi", full-width letters → plain ones,
   no-break space → space), per character cluster, so combining accents compose. Text that
   is already NFKC is copied as is (the common case, and cheap).
3. **De-hyphenation**: a word broken at a line end is rejoined ("infor-\\nmation" →
   "information") when a letter precedes the hyphen and a lowercase letter follows the line
   break. Names ("Jean-\\nPierre"), numbers ("2020-\\n2021") and list dashes are left alone.
4. **Whitespace**: runs of spaces/tabs inside a line become one space, trailing spaces go,
   at most one blank line in a row, no blank lines at the start or end of a block. Leading
   indentation is kept (nested lists, quotes).

Markdown fenced code blocks are left exactly as written by stages 2-4.

**Repeated headers and footers** (PDFs): a line counts as one when, ignoring digits and
case, it is among the first two or last two lines of at least 60 % of the pages with text,
and of at least 3 pages ("Page 3 of 10" and "Page 4 of 10" match). Those lines are removed
from every page where they sit in that position.
"""

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from app.rag.ingestion.offsets import ChainedMap, OffsetMap, TextBuilder
from app.rag.ingestion.parsed import ExtractionError, ParsedDocument, TextBlock
from app.rag.ingestion.text import _FENCE, _closes

EXTRACTION_EMPTY = "EXTRACTION_EMPTY"

HEADER_ZONE_LINES = 2
HEADER_MIN_PAGES = 3
HEADER_MIN_SHARE = 0.6

_NEWLINE_LIKE = {"\r": "\n", "\f": "\n", "\v": "\n", "\u2028": "\n", "\u2029": "\n"}


# Unicode puts control (Cc) and format (Cf) characters only in planes 0, 1 and 14. Scanning
# just those keeps import fast (about 0.05 s instead of 0.6 s for all 1.1 M code points);
# a test checks the result against a full scan.
_PLANES_WITH_INVISIBLES = (0x00000, 0x10000, 0xE0000)


def _invisible_characters() -> str:
    """Control (Cc) and format (Cf) characters, minus tab and newline, as a regex class."""
    chars = [
        chr(c)
        for plane in _PLANES_WITH_INVISIBLES
        for c in range(plane, plane + 0x10000)
        if unicodedata.category(chr(c)) in ("Cc", "Cf") and chr(c) not in "\t\n"
    ]
    return "".join(re.escape(ch) for ch in chars)


# Line/paragraph separators are category Zl/Zp, not Cc/Cf: add them explicitly so stage 1
# turns them into newlines.
_INVISIBLE = re.compile(f"[{_invisible_characters()}\u2028\u2029]")
_HYPHEN_BREAK = re.compile(r"([^\W\d_])-\n[ \t]*(?=[^\W\d_])")
_SPACE_RUN = re.compile(r"(?<=\S)[ \t]{2,}|(?<=\S)\t")
_DIGITS = re.compile(r"\d+")


@dataclass(frozen=True, slots=True)
class CleanedBlock:
    text: str
    page: int | None
    heading_path: tuple[str, ...]
    offsets: ChainedMap  # cleaned position → position in the original block text


@dataclass(frozen=True, slots=True)
class CleanedDocument:
    blocks: list[CleanedBlock]
    page_count: int | None
    stats: dict[str, int] = field(default_factory=dict)


# --- stage 1: characters (and header/footer deletions) -----------------------------------------


def _characters(text: str, deletions: list[tuple[int, int]]) -> tuple[str, OffsetMap, int]:
    builder = TextBuilder()
    removed = 0
    position = 0
    cuts = sorted(deletions)
    for match in _INVISIBLE.finditer(text):
        cuts.append((match.start(), match.end()))
    cuts.sort()
    for start, end in cuts:
        if start < position:  # overlaps a deletion already applied
            start = position
        if end <= start:
            continue
        builder.keep(text, position, start)
        char = text[start]
        if end - start == 1 and char in _NEWLINE_LIKE:
            # "\r\n" → just "\n" (the "\n" follows and is kept); lone "\r", "\f" … → "\n"
            if not (char == "\r" and text[end : end + 1] == "\n"):
                builder.put("\n", start)
        elif end - start == 1:
            removed += 1
        position = end
    builder.keep(text, position, len(text))
    cleaned, offsets = builder.build()
    return cleaned, offsets, removed


# --- code fences (left alone by the later stages) ----------------------------------------------


def _code_ranges(text: str) -> list[tuple[int, int]]:
    """[start, end) character ranges of fenced code blocks, fences included."""
    ranges: list[tuple[int, int]] = []
    fence: str | None = None
    start = position = 0
    for line in text.split("\n"):
        line_end = position + len(line) + 1
        if fence is None:
            opening = _FENCE.match(line)
            if opening:
                fence, start = opening.group(1), position
        elif _closes(fence, line):
            ranges.append((start, min(line_end, len(text))))
            fence = None
        position = line_end
    if fence is not None:
        ranges.append((start, len(text)))
    return ranges


def _outside_code(text: str) -> list[tuple[int, int, bool]]:
    """(start, end, is_code) pieces covering the whole text, in order."""
    pieces: list[tuple[int, int, bool]] = []
    position = 0
    for start, end in _code_ranges(text):
        if start > position:
            pieces.append((position, start, False))
        pieces.append((start, end, True))
        position = end
    if position < len(text):
        pieces.append((position, len(text), False))
    return pieces


# --- stage 2: NFKC -----------------------------------------------------------------------------


def _nfkc(text: str) -> tuple[str, OffsetMap]:
    builder = TextBuilder()
    if unicodedata.is_normalized("NFKC", text):
        builder.keep(text, 0, len(text))
        return builder.build()
    for start, end, is_code in _outside_code(text):
        if is_code:
            builder.keep(text, start, end)
            continue
        cluster = start
        for i in range(start + 1, end + 1):
            if i < end and unicodedata.combining(text[i]):
                continue  # still the same cluster (base + combining marks)
            original = text[cluster:i]
            normalized = unicodedata.normalize("NFKC", original)
            if normalized == original:
                builder.keep(text, cluster, i)
            else:
                builder.put(normalized, cluster)
            cluster = i
    return builder.build()


# --- stage 3: de-hyphenation -------------------------------------------------------------------


def _dehyphenate(text: str) -> tuple[str, OffsetMap, int]:
    builder = TextBuilder()
    joined = 0
    for start, end, is_code in _outside_code(text):
        if is_code:
            builder.keep(text, start, end)
            continue
        position = start
        for match in _HYPHEN_BREAK.finditer(text, start, end):
            following = text[match.end() : match.end() + 1]
            if not following.islower():
                continue
            builder.keep(text, position, match.start(1) + 1)  # up to the letter before "-"
            position = match.end()  # skip "-\n" and indentation
            joined += 1
        builder.keep(text, position, end)
    cleaned, offsets = builder.build()
    return cleaned, offsets, joined


# --- stage 4: whitespace -----------------------------------------------------------------------


def _whitespace(text: str) -> tuple[str, OffsetMap]:
    builder = TextBuilder()
    code = _code_ranges(text)
    lines: list[tuple[int, int, bool]] = []  # (start, end, in_code) per line, without "\n"
    position = 0
    for line in text.split("\n"):
        end = position + len(line)
        in_code = any(cs <= position < ce for cs, ce in code)
        lines.append((position, end, in_code))
        position = end + 1
    emitted = False  # anything emitted yet (to drop leading blank lines)
    blank_pending = False
    for start, end, in_code in lines:
        content_end = end if in_code else len(text[start:end].rstrip(" \t")) + start
        if not in_code and content_end == start:
            blank_pending = emitted  # remember one blank line, if not at the start
            continue
        if emitted:
            builder.put("\n", start - 1)
            if blank_pending:
                builder.put("\n", start - 1)
        blank_pending = False
        if in_code:
            builder.keep(text, start, end)
        else:
            cursor = start
            for run in _SPACE_RUN.finditer(text, start, content_end):
                builder.keep(text, cursor, run.start())
                builder.put(" ", run.start())
                cursor = run.end()
            builder.keep(text, cursor, content_end)
        emitted = True
    return builder.build()


# --- repeated headers and footers --------------------------------------------------------------


def _line_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of non-blank lines, end including the newline when there is one."""
    spans = []
    position = 0
    for line in text.split("\n"):
        end = position + len(line)
        if line.strip():
            spans.append((position, min(end + 1, len(text))))
        position = end + 1
    return spans


def _key(text: str, span: tuple[int, int]) -> str:
    return _DIGITS.sub("#", text[span[0] : span[1]].strip().lower())


def _header_footer_deletions(blocks: list[TextBlock]) -> list[list[tuple[int, int]]]:
    deletions: list[list[tuple[int, int]]] = [[] for _ in blocks]
    paged = [i for i, b in enumerate(blocks) if b.page is not None]
    if len(paged) < HEADER_MIN_PAGES:
        return deletions
    threshold = max(HEADER_MIN_PAGES, math.ceil(HEADER_MIN_SHARE * len(paged)))
    zones: dict[int, tuple[list[tuple[int, int]], list[tuple[int, int]]]] = {}
    top_counts: Counter[str] = Counter()
    bottom_counts: Counter[str] = Counter()
    for i in paged:
        spans = _line_spans(blocks[i].text)
        top = spans[:HEADER_ZONE_LINES]
        bottom = [s for s in spans[-HEADER_ZONE_LINES:] if s not in top]
        zones[i] = (top, bottom)
        top_counts.update({_key(blocks[i].text, s) for s in top})
        bottom_counts.update({_key(blocks[i].text, s) for s in bottom})
    for i, (top, bottom) in zones.items():
        text = blocks[i].text
        deletions[i] += [s for s in top if top_counts[_key(text, s)] >= threshold]
        deletions[i] += [s for s in bottom if bottom_counts[_key(text, s)] >= threshold]
    return deletions


# --- the document ------------------------------------------------------------------------------


def clean_document(document: ParsedDocument) -> CleanedDocument:
    deletions = _header_footer_deletions(document.blocks)
    cleaned: list[CleanedBlock] = []
    stats = Counter[str]()
    for block, cuts in zip(document.blocks, deletions, strict=True):
        stats["header_footer_lines_removed"] += len(cuts)
        text, first, removed = _characters(block.text, cuts)
        stats["invisible_characters_removed"] += removed
        text, second = _nfkc(text)
        text, third, joined = _dehyphenate(text)
        stats["words_rejoined"] += joined
        text, fourth = _whitespace(text)
        if not text.strip():
            stats["blocks_emptied"] += 1
            continue
        offsets = ChainedMap((first, second, third, fourth))
        cleaned.append(CleanedBlock(text, block.page, block.heading_path, offsets))
    if not cleaned:
        raise ExtractionError(EXTRACTION_EMPTY, "The document contains no usable text.")
    return CleanedDocument(cleaned, document.page_count, dict(stats))
