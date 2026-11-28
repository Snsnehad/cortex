"""Structure-aware chunking of a cleaned document (TASK-06.05).

The **document text** is the cleaned blocks joined by a blank line; every chunk is a
contiguous slice of it, and ``char_start``/``char_end`` point into it.

How chunks are cut, from the largest structure down:

1. **Sections**: consecutive blocks with the same heading path. A chunk never crosses into
   another section. PDF pages have no headings, so a paragraph running onto the next page
   can stay in one chunk.
2. **Paragraphs**: a chunk that is full backs off to the last paragraph boundary, if that
   keeps it at least half full.
3. **Sentences** are the units chunks are packed from (a fenced code block is one unit).
4. **Tokens**: a sentence (or code line) longer than a chunk is cut into word windows; a
   single "word" longer than a chunk is cut by characters.

Size: at most ``min(chunk_size_tokens, max_input_tokens - 2)`` tokens per chunk; the model
adds two special tokens of its own, so a chunk of exactly its limit would be cut short.
Overlap: the next chunk repeats whole trailing sentences of the previous one, up to
``chunk_overlap_tokens``.

The result is deterministic: the same document and settings always give the same chunks,
and ``chunk_id(document_id, embedding_profile, index)`` gives them the same ids, so
re-processing overwrites instead of duplicating.
"""

import hashlib
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from app.models.document import chunk_id
from app.rag.chunking.tokens import TokenCounter
from app.rag.ingestion.clean import CleanedDocument, _code_ranges

SEPARATOR = "\n\n"
SPECIAL_TOKENS = 2  # e.g. [CLS] and [SEP]
SECTION_PATH_MAX = 1000  # document_chunks.section_path is varchar(1000)
SECTION_SEPARATOR = " > "

_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n\s*")
_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"')\]]*\s+")
_WORD = re.compile(r"\S+")


@dataclass(frozen=True, slots=True)
class Chunk:
    index: int
    id: uuid.UUID
    text: str
    token_count: int
    char_start: int
    char_end: int
    page_start: int | None
    page_end: int | None
    section_path: str | None
    content_hash: str


@dataclass(frozen=True, slots=True)
class _Piece:
    start: int
    end: int
    tokens: int
    ends_paragraph: bool


def document_text(document: CleanedDocument) -> str:
    return SEPARATOR.join(block.text for block in document.blocks)


def chunk_budget(chunk_size_tokens: int, max_input_tokens: int) -> int:
    return max(1, min(chunk_size_tokens, max_input_tokens - SPECIAL_TOKENS))


class _Splitter:
    def __init__(self, text: str, budget: int, count: Callable[[str], int]) -> None:
        self.text = text
        self.budget = budget
        self.count = count

    def pieces(self, start: int, end: int) -> list[_Piece]:
        """Sentence-sized pieces of text[start:end], each within the budget."""
        pieces: list[_Piece] = []
        for p_start, p_end, is_code in self._paragraphs(start, end):
            units = self._lines(p_start, p_end) if is_code else self._sentences(p_start, p_end)
            for u_start, u_end in units:
                pieces.extend(self._fit(u_start, u_end))
            if pieces:
                last = pieces[-1]
                pieces[-1] = _Piece(last.start, last.end, last.tokens, ends_paragraph=True)
        return pieces

    def _paragraphs(self, start: int, end: int) -> list[tuple[int, int, bool]]:
        code = [(start + s, start + e) for s, e in _code_ranges(self.text[start:end])]
        spans: list[tuple[int, int, bool]] = []
        position = start
        for c_start, c_end in code:
            spans += [(s, e, False) for s, e in self._split(position, c_start, _PARAGRAPH_BREAK)]
            spans.append((c_start, self._rstrip(c_start, c_end), True))
            position = c_end
        spans += [(s, e, False) for s, e in self._split(position, end, _PARAGRAPH_BREAK)]
        return [(s, e, c) for s, e, c in spans if self.text[s:e].strip()]

    def _sentences(self, start: int, end: int) -> list[tuple[int, int]]:
        return self._split(start, end, _SENTENCE_END)

    def _lines(self, start: int, end: int) -> list[tuple[int, int]]:
        if self.count(self.text[start:end]) <= self.budget:
            return [(start, end)]  # a code block that fits stays whole
        return self._split(start, end, re.compile(r"\n"))

    def _split(self, start: int, end: int, separator: re.Pattern[str]) -> list[tuple[int, int]]:
        """Non-blank spans of text[start:end] between separators, without edge whitespace."""
        spans = []
        position = start
        for match in separator.finditer(self.text, start, end):
            spans.append((position, match.start()))
            position = match.end()
        spans.append((position, end))
        trimmed = [(self._lstrip(s, e), self._rstrip(s, e)) for s, e in spans]
        return [(s, e) for s, e in trimmed if e > s]

    def _lstrip(self, start: int, end: int) -> int:
        while start < end and self.text[start].isspace():
            start += 1
        return start

    def _rstrip(self, start: int, end: int) -> int:
        while end > start and self.text[end - 1].isspace():
            end -= 1
        return end

    def _fit(self, start: int, end: int) -> list[_Piece]:
        """The unit itself if it fits; otherwise word windows (or character cuts)."""
        tokens = self.count(self.text[start:end])
        if tokens <= self.budget:
            return [_Piece(start, end, tokens, ends_paragraph=False)]
        pieces: list[_Piece] = []
        window_start: int | None = None
        window_end = start
        for word in _WORD.finditer(self.text, start, end):
            if window_start is None:
                window_start = word.start()
            if self.count(self.text[window_start : word.end()]) <= self.budget:
                window_end = word.end()
                continue
            if window_end > window_start:
                pieces.append(self._piece(window_start, window_end))
            window_start = word.start()
            if self.count(self.text[word.start() : word.end()]) > self.budget:
                pieces.extend(self._cut(word.start(), word.end()))
                window_start = None
            window_end = word.end()
        if window_start is not None and window_end > window_start:
            pieces.append(self._piece(window_start, window_end))
        return pieces

    def _cut(self, start: int, end: int) -> list[_Piece]:
        """A single 'word' longer than a chunk: cut by characters, each cut within budget."""
        pieces = []
        while start < end:
            low, high = start + 1, end
            while low < high:  # the longest prefix that still fits
                middle = (low + high + 1) // 2
                if self.count(self.text[start:middle]) <= self.budget:
                    low = middle
                else:
                    high = middle - 1
            pieces.append(self._piece(start, low))
            start = low
        return pieces

    def _piece(self, start: int, end: int) -> _Piece:
        return _Piece(start, end, self.count(self.text[start:end]), ends_paragraph=False)


def _pack(
    text: str, pieces: list[_Piece], budget: int, overlap: int, count: Callable[[str], int]
) -> list[tuple[int, int]]:
    """Greedy packing of pieces into (start, end) spans; see the module docstring."""
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(pieces):
        j = i + 1  # a single piece always fits (the splitter guarantees it)
        while j < len(pieces) and count(text[pieces[i].start : pieces[j].end]) <= budget:
            j += 1
        if j < len(pieces):  # full: prefer to end at a paragraph boundary
            for boundary in range(j, i + 1, -1):
                if pieces[boundary - 1].ends_paragraph:
                    if count(text[pieces[i].start : pieces[boundary - 1].end]) * 2 >= budget:
                        j = boundary
                    break
        spans.append((pieces[i].start, pieces[j - 1].end))
        if j >= len(pieces):
            break
        back, repeated = 0, 0
        while j - back - 1 > i and repeated + pieces[j - back - 1].tokens <= overlap:
            repeated += pieces[j - back - 1].tokens
            back += 1
        i = j - back
    return spans


def chunk_document(
    document: CleanedDocument,
    *,
    document_id: uuid.UUID,
    embedding_profile: str,
    chunk_size_tokens: int,
    chunk_overlap_tokens: int,
    max_input_tokens: int,
    counter: TokenCounter,
) -> list[Chunk]:
    text = document_text(document)
    budget = chunk_budget(chunk_size_tokens, max_input_tokens)
    splitter = _Splitter(text, budget, counter.count)

    block_spans: list[tuple[int, int]] = []
    position = 0
    for block in document.blocks:
        block_spans.append((position, position + len(block.text)))
        position += len(block.text) + len(SEPARATOR)

    # Sections: runs of consecutive blocks with the same heading path.
    sections: list[tuple[int, int, tuple[str, ...]]] = []
    for block, (start, end) in zip(document.blocks, block_spans, strict=True):
        if sections and sections[-1][2] == block.heading_path:
            sections[-1] = (sections[-1][0], end, block.heading_path)
        else:
            sections.append((start, end, block.heading_path))

    chunks: list[Chunk] = []
    for start, end, path in sections:
        pieces = splitter.pieces(start, end)
        for c_start, c_end in _pack(text, pieces, budget, chunk_overlap_tokens, counter.count):
            chunk_text = text[c_start:c_end]
            pages = [
                block.page
                for block, (b_start, b_end) in zip(document.blocks, block_spans, strict=True)
                if block.page is not None and b_start < c_end and c_start < b_end
            ]
            index = len(chunks)
            chunks.append(
                Chunk(
                    index=index,
                    id=chunk_id(document_id, embedding_profile, index),
                    text=chunk_text,
                    token_count=counter.count(chunk_text),
                    char_start=c_start,
                    char_end=c_end,
                    page_start=min(pages) if pages else None,
                    page_end=max(pages) if pages else None,
                    section_path=SECTION_SEPARATOR.join(path)[:SECTION_PATH_MAX] or None,
                    content_hash=hashlib.sha256(chunk_text.encode()).hexdigest(),
                )
            )
    return chunks
