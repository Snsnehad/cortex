"""Retrieval metrics for the evaluation (TASK-14.03): Recall@k, MRR, latency percentiles.

A retrieved chunk is **relevant** to a gold entry when it is in the same document and

* for a PDF: its pages (``page_start``..``page_end``) include one of the gold pages;
* otherwise: its section path below the document title is exactly the gold section (chunks
  never cross sections, so a chunk sits in one).

Per question, with the ranked chunks one retrieval returned:

* **Recall@k**: the share of the question's facts found in the first k chunks (a fact is
  found when a chunk is relevant to any of its places). A single-fact question scores 0 or
  1; a two-fact question 0, 0.5 or 1.
* **Reciprocal rank**: 1 / the rank of the first chunk relevant to any fact, 0 if none was
  returned. MRR is its mean.

Unanswerable questions have no gold and are left out of both; their scores are reported
separately (how sure the retriever was about nothing).
"""

import math
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.rag.evaluation.questions import EvalQuestion, Gold

SECTION_SEPARATOR = " > "  # as the chunker joins heading paths


@dataclass(frozen=True, slots=True)
class Located:
    """Where a retrieved chunk is: enough to judge it against gold labels."""

    document: str  # the corpus document id
    page_start: int | None
    page_end: int | None
    section_path: str | None  # the full heading path, document title first
    score: float = 0.0


def section_below_title(section_path: str | None) -> tuple[str, ...]:
    if not section_path:
        return ()
    return tuple(section_path.split(SECTION_SEPARATOR)[1:])


def is_relevant(chunk: Located, gold: Gold) -> bool:
    if chunk.document != gold.document:
        return False
    if gold.pages is not None:
        if chunk.page_start is None:
            return False
        end = chunk.page_end if chunk.page_end is not None else chunk.page_start
        return any(chunk.page_start <= page <= end for page in gold.pages)
    return section_below_title(chunk.section_path) == gold.section


@dataclass(frozen=True, slots=True)
class QuestionScore:
    question_id: str
    type: str
    facts: int
    # Rank (from 1) at which each fact was first found; None: not in the returned chunks.
    fact_ranks: tuple[int | None, ...]
    first_relevant_rank: int | None

    def recall_at(self, k: int) -> float:
        found = sum(1 for rank in self.fact_ranks if rank is not None and rank <= k)
        return found / self.facts

    @property
    def reciprocal_rank(self) -> float:
        return 1 / self.first_relevant_rank if self.first_relevant_rank else 0.0


def score_question(question: EvalQuestion, ranked: Sequence[Located]) -> QuestionScore:
    if not question.gold:
        raise ValueError(f"{question.id} has no gold labels to score against")
    facts = sorted({gold.fact for gold in question.gold})
    fact_ranks: list[int | None] = []
    for fact in facts:
        places = [gold for gold in question.gold if gold.fact == fact]
        fact_ranks.append(
            next(
                (
                    rank
                    for rank, chunk in enumerate(ranked, start=1)
                    if any(is_relevant(chunk, gold) for gold in places)
                ),
                None,
            )
        )
    first = min((rank for rank in fact_ranks if rank is not None), default=None)
    return QuestionScore(question.id, question.type.value, len(facts), tuple(fact_ranks), first)


@dataclass(frozen=True, slots=True)
class Summary:
    questions: int
    recall: dict[int, float]  # k → mean Recall@k
    mrr: float


def summarise(scores: Sequence[QuestionScore], ks: Iterable[int] = (5, 10)) -> Summary:
    if not scores:
        return Summary(0, dict.fromkeys(ks, 0.0), 0.0)
    return Summary(
        questions=len(scores),
        recall={k: statistics.fmean(s.recall_at(k) for s in scores) for k in ks},
        mrr=statistics.fmean(s.reciprocal_rank for s in scores),
    )


def percentile(values: Sequence[float], p: float) -> float:
    """The p-th percentile (0-100), nearest rank: always one of the measured values."""
    if not values:
        raise ValueError("no values")
    if not 0 < p <= 100:
        raise ValueError("p must be in (0, 100]")
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]
