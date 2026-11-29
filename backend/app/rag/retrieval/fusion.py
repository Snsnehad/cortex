"""Hybrid fusion: weighted reciprocal rank fusion (TASK-09.01, ADR-013).

Dense and keyword retrieval score on different scales (cosine similarity vs BM25), so their
scores cannot be added. RRF uses only the **ranks**: a chunk at rank r of list i earns
``wᵢ / (k + r)``, summed over the lists it appears in::

    score(chunk) = Σᵢ wᵢ / (k + rankᵢ(chunk))        (ranks start at 1)

``k`` (``rag.rrf_k``, default 60, the value from the original paper) dampens the advantage
of the very top ranks; the weights (``rag.dense_weight`` / ``rag.sparse_weight``) let one
retriever count more. A chunk found by both lists usually beats one found by only one.

Rules, all deterministic:

* A chunk appears once in the result. Within one list only its first (best) occurrence
  counts; across lists the contributions add up.
* A list with weight 0 is ignored entirely (its chunks are not added).
* Order: fused score (higher first); ties are broken by the best rank the chunk reached in
  any list, then by the number of lists that found it, then by chunk id, so the same input
  always gives the same output.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from app.rag.index.vector_index import Hit


@dataclass(frozen=True, slots=True)
class FusedHit:
    hit: Hit  # the first hit seen for this chunk (its ids and payload)
    score: float  # the fused RRF score
    ranks: Mapping[str, int] = field(default_factory=dict)  # list name → 1-based rank
    scores: Mapping[str, float] = field(default_factory=dict)  # list name → original score

    @property
    def id(self) -> uuid.UUID:
        return self.hit.id

    def as_hit(self) -> Hit:
        """The hit with the fused score (what hydration and the response show)."""
        return replace(self.hit, score=self.score)


def reciprocal_rank_fusion(
    lists: Mapping[str, tuple[Sequence[Hit], float]],
    *,
    k: int,
    limit: int,
) -> list[FusedHit]:
    """Fuse ``{name: (hits in rank order, weight)}`` into at most ``limit`` chunks."""
    if k < 1:
        raise ValueError("k must be at least 1")
    if limit < 1:
        raise ValueError("limit must be at least 1")
    for name, (_, weight) in lists.items():
        if weight < 0:
            raise ValueError(f"the weight of {name!r} must not be negative")

    first_hit: dict[uuid.UUID, Hit] = {}
    totals: dict[uuid.UUID, float] = {}
    ranks: dict[uuid.UUID, dict[str, int]] = {}
    scores: dict[uuid.UUID, dict[str, float]] = {}
    for name, (hits, weight) in lists.items():
        if weight == 0:
            continue
        seen: set[uuid.UUID] = set()
        for hit in hits:
            if hit.id in seen:
                continue  # only the best occurrence counts, and the rest moves up
            seen.add(hit.id)
            position = len(seen)  # rank among this list's distinct chunks
            first_hit.setdefault(hit.id, hit)
            totals[hit.id] = totals.get(hit.id, 0.0) + weight / (k + position)
            ranks.setdefault(hit.id, {})[name] = position
            scores.setdefault(hit.id, {})[name] = hit.score

    def order(chunk_id: uuid.UUID) -> tuple[float, int, int, str]:
        return (
            -totals[chunk_id],
            min(ranks[chunk_id].values()),
            -len(ranks[chunk_id]),
            str(chunk_id),
        )

    return [
        FusedHit(
            hit=first_hit[chunk_id],
            score=totals[chunk_id],
            ranks=ranks[chunk_id],
            scores=scores[chunk_id],
        )
        for chunk_id in sorted(totals, key=order)[:limit]
    ]
