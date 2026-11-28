"""Counting tokens for chunk sizes (TASK-06.05).

Chunk sizes are measured in the embedding model's tokens: the model reads at most
``embeddings.max_input_tokens`` (512 for bge-small) and silently ignores the rest.

Until the model's own tokenizer arrives with the embedding model (Phase 7; project owner's
decision of 2026-11-28 to approximate for now), ``ApproximateTokenCounter`` estimates, and
it **deliberately overestimates**: chunks then come out somewhat smaller than they could be,
but never longer than the model can read. The rules, per piece of text:

* a word: at least 1 token, plus 1 per 4 letters beyond the first 4 (WordPiece splits rare
  and long words into sub-word pieces);
* a run of digits: 1 token per 3 digits;
* each punctuation or symbol character: 1 token;
* each CJK / Hangul / kana character: 1 token (those scripts are tokenized per character).

Phase 7 replaces this with the exact tokenizer behind the same ``TokenCounter`` protocol
and measures how far off the estimate was.
"""

import math
import re
from typing import Protocol


class TokenCounter(Protocol):
    def count(self, text: str) -> int: ...


# CJK unified ideographs, Hiragana/Katakana, Hangul syllables (and their extensions).
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
_PIECE = re.compile(rf"[{_CJK}]|\d+|[^\W\d_{_CJK}]+|[^\w\s]|_")


class ApproximateTokenCounter:
    def count(self, text: str) -> int:
        total = 0
        for match in _PIECE.finditer(text):
            piece = match.group()
            if piece.isdigit():
                total += math.ceil(len(piece) / 3)
            elif piece.isalpha() and len(piece) > 1:
                total += 1 + max(0, math.ceil((len(piece) - 4) / 4))
            else:
                total += 1  # punctuation, a CJK character, a one-letter word
        return total
