"""Mapping positions in cleaned text back to the original text (TASK-06.04).

Cleaning deletes, replaces and rejoins characters, but citations must point at the original
document. A per-character table would cost tens of megabytes for a large document, so a map
stores **segments** instead:

* a *linear* segment copies the original one-to-one: cleaned position ``out + k`` comes
  from original position ``src + k``;
* a *replacement* segment (e.g. "ﬁ" → "fi", "\\r" → "\\n") maps all of its characters to
  the start of what it replaced.

Each cleaning stage builds one map (``TextBuilder``); a ``ChainedMap`` walks a position back
through all stages. Lookups are a binary search per stage.
"""

from bisect import bisect_right
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class OffsetMap:
    out_starts: list[int]
    src_starts: list[int]
    linear: list[bool]
    out_length: int

    def to_source(self, position: int) -> int:
        """The source position a cleaned position came from (``position`` may equal the
        length: the end maps to just after the last mapped character)."""
        if not self.out_starts:
            return 0
        if position >= self.out_length:
            last = len(self.out_starts) - 1
            span = self.out_length - self.out_starts[last]
            return self.src_starts[last] + (span if self.linear[last] else 1)
        segment = bisect_right(self.out_starts, position) - 1
        offset = position - self.out_starts[segment]
        return self.src_starts[segment] + (offset if self.linear[segment] else 0)


@dataclass(frozen=True, slots=True)
class ChainedMap:
    """Stage maps from first to last; ``to_original`` walks back through all of them."""

    maps: tuple[OffsetMap, ...] = ()

    def then(self, stage: OffsetMap) -> "ChainedMap":
        return ChainedMap((*self.maps, stage))

    def to_original(self, position: int) -> int:
        for stage in reversed(self.maps):
            position = stage.to_source(position)
        return position


@dataclass
class TextBuilder:
    """Builds a stage's output text together with its OffsetMap."""

    _parts: list[str] = field(default_factory=list)
    _out_starts: list[int] = field(default_factory=list)
    _src_starts: list[int] = field(default_factory=list)
    _linear: list[bool] = field(default_factory=list)
    _length: int = 0

    def keep(self, source: str, start: int, end: int) -> None:
        """Copy ``source[start:end]`` unchanged."""
        if end <= start:
            return
        last = len(self._out_starts) - 1
        contiguous = (
            last >= 0
            and self._linear[last]
            and self._src_starts[last] + (self._length - self._out_starts[last]) == start
        )
        if not contiguous:
            self._out_starts.append(self._length)
            self._src_starts.append(start)
            self._linear.append(True)
        self._parts.append(source[start:end])
        self._length += end - start

    def put(self, text: str, source_position: int) -> None:
        """Emit ``text`` as a replacement for what starts at ``source_position``."""
        if not text:
            return
        self._out_starts.append(self._length)
        self._src_starts.append(source_position)
        self._linear.append(False)
        self._parts.append(text)
        self._length += len(text)

    def build(self) -> tuple[str, OffsetMap]:
        text = "".join(self._parts)
        return text, OffsetMap(self._out_starts, self._src_starts, self._linear, len(text))
