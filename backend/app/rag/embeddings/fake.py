"""A deterministic embedder for tests (TASK-07.01): no model, no network, no randomness.

Each word is hashed to a dimension and a sign ("feature hashing"); a text's vector is the
L2-normalised sum of its words. So texts sharing words are closer (higher cosine) than
texts that do not, which is enough for retrieval tests to be meaningful, and the same
text always gives the same vector, in every process.
"""

import hashlib
import math
import re
from collections.abc import Sequence

from app.rag.embeddings.base import Vector

_WORD = re.compile(r"\w+")


class FakeEmbedder:
    def __init__(self, dimensions: int = 384, model: str = "fake-hashing") -> None:
        if dimensions < 2:
            raise ValueError("dimensions must be at least 2")
        self._dimensions = dimensions
        self._model = model
        self.calls: list[int] = []  # texts per embed_documents call, for tests

    @property
    def model(self) -> str:
        return self._model

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        self.calls.append(len(texts))
        return [self.vector(text) for text in texts]

    async def embed_query(self, text: str) -> Vector:
        return self.vector(text)

    async def aclose(self) -> None:
        return None

    def vector(self, text: str) -> Vector:
        values = [0.0] * self._dimensions
        for word in _WORD.findall(text.lower()):
            digest = hashlib.sha256(word.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % self._dimensions
            values[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in values))
        if norm == 0.0:  # no words at all: a fixed unit vector, never NaN
            values[0] = 1.0
            return values
        return [v / norm for v in values]
