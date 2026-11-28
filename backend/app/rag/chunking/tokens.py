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

**Measured (2026-11-28, TASK-07.01) against bge-small's real tokenizer:** the estimate is
1.2-1.9x the real count for English (chunks come out up to half the intended size), but
it *undercounts* long compound words (0.70x for a German sentence), so the "never too
long" intent does not hold for every language. ``TokenizerCounter`` gives exact counts from
the model's own tokenizer; the ingest worker switches to it when it loads the model
(TASK-07.05). ADR-024 records this.
"""

import math
import re
from typing import Protocol

from tokenizers import Tokenizer


class TokenCounter(Protocol):
    def count(self, text: str) -> int: ...


# CJK unified ideographs, Hiragana/Katakana, Hangul syllables (and their extensions).
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
_PIECE = re.compile(rf"[{_CJK}]|\d+|[^\W\d_{_CJK}]+|[^\w\s]|_")


class TokenizerCounter:
    """Exact counts from the embedding model's own tokenizer (TASK-07.01).

    Special tokens are not counted: the chunk budget already leaves room for them. The
    tokenizer is copied, because the model's instance truncates to its input limit (a
    count must see the whole text) and must keep doing so for embedding."""

    def __init__(self, tokenizer: Tokenizer) -> None:
        self._tokenizer = Tokenizer.from_str(tokenizer.to_str())
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()

    def count(self, text: str) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)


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
