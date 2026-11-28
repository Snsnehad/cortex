"""The embedding provider interface (TASK-07.01).

Every provider turns texts into dense vectors of a fixed size. Documents (chunks) and
queries are embedded through separate methods, because some models encode them
differently (a query prefix, an instruction); callers never need to know which.

Errors say whether retrying can help, so the ingest worker can map them to transient or
permanent job failures:

* ``EmbeddingUnavailableError``: the provider is busy, down or slow (timeouts, connection
  errors, 429, 5xx). Retry later.
* ``EmbeddingRequestError``: the request itself is wrong or refused (bad credentials, an
  unknown model, a response of the wrong shape or size). Retrying the same thing fails
  the same way.

Messages never contain the texts being embedded or any credential.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

Vector = list[float]


@dataclass(frozen=True, slots=True)
class SparseVector:
    """Term ids and weights (BM25 for documents; Qdrant applies IDF itself)."""

    indices: tuple[int, ...]
    values: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.indices) != len(self.values):
            raise ValueError("a sparse vector needs one value per index")

    def to_json(self) -> dict[str, Any]:
        return {"indices": list(self.indices), "values": list(self.values)}


class EmbeddingError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class EmbeddingUnavailableError(EmbeddingError):
    """Temporary: worth retrying later."""


class EmbeddingRequestError(EmbeddingError):
    """Permanent for this request and configuration: retrying will not help."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    @property
    def model(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        """One vector per text, in order. An empty input returns an empty list."""
        ...

    async def embed_query(self, text: str) -> Vector: ...

    async def aclose(self) -> None:
        """Release connections or models; called once on shutdown."""
        ...


def check_vectors(vectors: Sequence[Sequence[float]], count: int, dimensions: int) -> list[Vector]:
    """What every provider returns: exactly ``count`` vectors of ``dimensions`` floats."""
    if len(vectors) != count:
        raise EmbeddingRequestError(
            f"The embedding provider returned {len(vectors)} vectors for {count} texts."
        )
    result: list[Vector] = []
    for vector in vectors:
        if len(vector) != dimensions:
            raise EmbeddingRequestError(
                f"The embedding provider returned vectors of {len(vector)} dimensions; "
                f"{dimensions} are configured."
            )
        result.append([float(value) for value in vector])
    return result
