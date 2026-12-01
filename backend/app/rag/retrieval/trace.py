"""What one retrieval did and how long each stage took (TASK-09.04).

A ``RetrievalTrace`` is started by the caller (it may time its own stages, such as scope
resolution) and completed by the retrieval pipeline, which records it in the Prometheus
metrics. It never holds the question or any text: only stage timings, counts and the mode,
so it can be logged and returned as it is.

Stages, in order (those that did not run are absent): ``scope``, ``dense_embed``,
``dense_search``, ``sparse_encode``, ``sparse_weigh``, ``sparse_search``, ``fuse``,
``hydrate``, ``rerank``.

Counts: ``dense_hits``, ``sparse_hits`` (what each retriever returned; absent when it did not
run), ``candidates`` (after fusion or the single retriever), ``hydrated`` (that PostgreSQL
confirmed), ``dropped`` (that it refused), ``reranked``, ``below_min_score``, ``returned``.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal

from app.core.metrics import (
    RETRIEVAL_DROPPED_HITS,
    RETRIEVAL_SEARCHES,
    RETRIEVAL_SECONDS,
    RETRIEVAL_STAGE_SECONDS,
)

Outcome = Literal["hits", "no_hits", "error"]


@dataclass
class RetrievalTrace:
    stages_ms: dict[str, float] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    total_ms: float | None = None  # set when the retrieval ends
    outcome: Outcome | None = None
    _started: float = field(default_factory=lambda: time.perf_counter(), repr=False)

    def add(self, stage: str, ms: float) -> None:
        self.stages_ms[stage] = round(ms, 1)

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Times the block as ``name`` (also when it raises: the time was spent)."""
        started = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, (time.perf_counter() - started) * 1000)

    def finish(self, *, mode: str, rerank: bool, outcome: Outcome) -> None:
        """Ends the trace and records it in the metrics (once; later calls do nothing)."""
        if self.total_ms is not None:
            return
        elapsed = time.perf_counter() - self._started
        self.total_ms = round(elapsed * 1000, 1)
        self.outcome = outcome
        for name, ms in self.stages_ms.items():
            RETRIEVAL_STAGE_SECONDS.labels(stage=name, mode=mode).observe(ms / 1000)
        RETRIEVAL_SECONDS.labels(mode=mode, rerank=str(rerank).lower()).observe(elapsed)
        RETRIEVAL_SEARCHES.labels(mode=mode, outcome=outcome).inc()
        dropped = self.counts.get("dropped", 0)
        if dropped:
            RETRIEVAL_DROPPED_HITS.inc(dropped)
