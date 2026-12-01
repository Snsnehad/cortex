"""The context builder: retrieved chunks → numbered, delimited sources for the prompt
(TASK-10.02).

Each source becomes one block::

    <source id="S1" file="handbook.pdf" pages="3-4" section="Leave > Annual">
    Full-time employees receive twenty-five days ...
    </source>

* **Order**: best score first (equal scores keep the retrieval order); a chunk that appears
  twice is used once. Sources are numbered ``S1..Sn`` in that order; the answer cites them
  as ``[S1]`` and the citation mapper (TASK-10.04) maps a label back to its chunk with
  ``BuiltContext.source``.
* **Budget**: blocks are added whole while the total stays within ``budget`` tokens
  (``rag.context_max_tokens``); a block that does not fit is left out (``omitted``) and
  smaller, lower-ranked blocks may still follow. Nothing is cut mid-text: a half passage
  could change its meaning. The answer model is configurable, so its tokenizer is unknown;
  counting uses ``ApproximateTokenCounter`` by default, which overestimates English (the
  budget holds; see ADR-037).
* **Untrusted content**: document text, filenames and section titles all come from
  uploads and may try to break out of their block or forge citations. Inside the text,
  anything resembling a ``<source>`` / ``</source>`` tag (also with brackets a model may
  read as ``<``: fullwidth, small-form, angle quotation and CJK/maths angle brackets) has
  its bracket replaced by ``(``, and citation-like markers (``[S2]``, ``[ s 12 ]``, also
  with fullwidth or lenticular brackets and fullwidth letters or digits) become ``(S2)``.
  Header values are normalised (NFKC), lose control characters, line breaks, quotes and
  angle brackets, and are capped in length. The prompt (TASK-10.03) tells the model that
  everything inside the blocks is data, not instructions.
"""

import re
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from app.rag.chunking.tokens import ApproximateTokenCounter, TokenCounter
from app.rag.retrieval.hydrate import RetrievedChunk

SOURCE_TAG = "source"
MAX_HEADER_VALUE_CHARS = 120
SEPARATOR = "\n\n"

# "<" and characters a model may read as one: fullwidth, small form, single angle quotation
# mark, CJK and mathematical angle brackets.
_OPENERS = "<\uff1c\ufe64\u2039\u3008\u27e8\u2329"


def tag_lookalike(*tags: str) -> re.Pattern[str]:
    """Matches the start of an opening or closing tag with any of these names, written with
    ``<`` or a look-alike bracket, in any case and spacing (for ``neutralize_tags``)."""
    names = "|".join(re.escape(tag) for tag in tags)
    return re.compile(rf"[{_OPENERS}](\s*/?\s*(?:{names}))", re.IGNORECASE)


_TAG_LOOKALIKE = tag_lookalike(SOURCE_TAG)
# [S1], [ s 12 ], and the same with fullwidth square or lenticular brackets, and
# fullwidth S or digits.
_CITATION_LOOKALIKE = re.compile(
    "["
    + r"\["
    + "\uff3b\u3010"
    + "]"
    + r"\s*([sS"
    + "\uff33\uff53"
    + r"])\s*"
    + "([0-9\uff10-\uff19]+)"
    + r"\s*[\]"
    + "\uff3d\u3011"
    + "]"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]")


@dataclass(frozen=True, slots=True)
class Source:
    label: str  # "S1"
    chunk: RetrievedChunk
    tokens: int  # of the whole block, delimiters included


@dataclass(frozen=True, slots=True)
class BuiltContext:
    text: str  # the blocks, separated by blank lines ("" when there are no sources)
    sources: list[Source]
    omitted: list[uuid.UUID]  # chunks that did not fit in the budget, best first
    duplicates: int  # chunks given more than once (used once)
    tokens: int  # estimated tokens of ``text``
    budget: int

    def source(self, label: str) -> Source | None:
        """The source a citation label names, or None (a label that was never supplied)."""
        for source in self.sources:
            if source.label == label:
                return source
        return None


class ContextBuilder:
    def __init__(self, *, budget: int, counter: TokenCounter | None = None) -> None:
        if budget < 1:
            raise ValueError("The context budget must be at least 1 token.")
        self._budget = budget
        self._counter = counter or ApproximateTokenCounter()

    def build(self, chunks: Sequence[RetrievedChunk]) -> BuiltContext:
        # sorted() is stable: equal scores keep the retrieval order.
        ranked = sorted(chunks, key=lambda c: -c.score)
        seen: set[uuid.UUID] = set()
        duplicates = 0
        blocks: list[str] = []
        sources: list[Source] = []
        omitted: list[uuid.UUID] = []
        used = 0
        separator_tokens = self._counter.count(SEPARATOR)
        for chunk in ranked:
            if chunk.chunk_id in seen:
                duplicates += 1
                continue
            seen.add(chunk.chunk_id)
            label = f"S{len(sources) + 1}"
            block = render_block(label, chunk)
            cost = self._counter.count(block) + (separator_tokens if blocks else 0)
            if used + cost > self._budget:
                omitted.append(chunk.chunk_id)
                continue
            used += cost
            blocks.append(block)
            sources.append(Source(label=label, chunk=chunk, tokens=self._counter.count(block)))
        return BuiltContext(
            text=SEPARATOR.join(blocks),
            sources=sources,
            omitted=omitted,
            duplicates=duplicates,
            tokens=used,
            budget=self._budget,
        )


def render_block(label: str, chunk: RetrievedChunk) -> str:
    attributes = [("id", label), ("file", chunk.document_filename)]
    pages = _pages(chunk.page_start, chunk.page_end)
    if pages:
        attributes.append(("pages", pages))
    if chunk.section_path:
        attributes.append(("section", chunk.section_path))
    header = " ".join(f'{name}="{header_value(value)}"' for name, value in attributes)
    return f"<{SOURCE_TAG} {header}>\n{neutralize(chunk.text.strip())}\n</{SOURCE_TAG}>"


def neutralize(text: str) -> str:
    """Document text that cannot close its block or forge a citation."""
    return _CITATION_LOOKALIKE.sub(_as_parenthesised_label, neutralize_tags(text, _TAG_LOOKALIKE))


def neutralize_tags(text: str, pattern: re.Pattern[str]) -> str:
    """Replaces the bracket of every tag look-alike ``pattern`` finds with ``(``."""
    return pattern.sub(lambda m: "(" + m.group(1), text)


def header_value(value: str) -> str:
    """A filename or section title made safe inside ``name="..."``: one line, no quotes or
    angle brackets, at most MAX_HEADER_VALUE_CHARS characters."""
    value = unicodedata.normalize("NFKC", value)
    value = _CONTROL.sub(" ", value)
    value = value.replace('"', "'").replace("<", "(").replace(">", ")")
    value = " ".join(value.split())  # every line break and tab becomes one space
    if len(value) > MAX_HEADER_VALUE_CHARS:
        value = value[: MAX_HEADER_VALUE_CHARS - 1].rstrip() + "…"
    return neutralize(value)


def _as_parenthesised_label(match: re.Match[str]) -> str:
    letter = unicodedata.normalize("NFKC", match.group(1)).upper()
    digits = unicodedata.normalize("NFKC", match.group(2))
    return f"({letter}{digits})"


def _pages(start: int | None, end: int | None) -> str:
    if start is None:
        return ""
    if end is None or end == start:
        return str(start)
    return f"{start}-{end}"
