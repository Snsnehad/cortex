"""Retrieval evaluation metrics (TASK-14.03): relevance, Recall@k, MRR, percentiles."""

import pytest

from app.rag.evaluation.questions import EvalQuestion, Gold
from app.rag.evaluation.retrieval import (
    Located,
    is_relevant,
    percentile,
    score_question,
    section_below_title,
    summarise,
)


def pdf(document: str, start: int, end: int | None = None) -> Located:
    return Located(document, start, end if end is not None else start, None)


def section(document: str, path: str) -> Located:
    return Located(document, None, None, path)


def question(gold: list[dict[str, object]], type_: str = "factual") -> EvalQuestion:
    evidence = [
        {
            "document": g["document"],
            **({"page": g["pages"][0]} if "pages" in g else {"section": g["section"]}),  # type: ignore[index]
            "text": "a quoted phrase",
        }
        for g in gold
    ]
    return EvalQuestion.model_validate(
        {
            "id": "q01",
            "type": type_,
            "question": "What is the answer here?",
            "answer": "It.",
            "gold": gold,
            "evidence": evidence,
        }
    )


# --- relevance ----------------------------------------------------------------------------------


def test_a_chunk_on_a_gold_page_is_relevant() -> None:
    gold = Gold(document="a", pages=(5, 9))

    assert is_relevant(pdf("a", 5), gold)
    assert is_relevant(pdf("a", 9), gold)
    assert is_relevant(pdf("a", 8, 10), gold)  # spans into page 9
    assert is_relevant(pdf("a", 3, 5), gold)  # ends on page 5
    assert not is_relevant(pdf("a", 6, 8), gold)  # between the gold pages
    assert not is_relevant(pdf("a", 10), gold)
    assert not is_relevant(pdf("b", 5), gold)  # same page, another document


def test_a_chunk_without_pages_never_matches_a_page() -> None:
    assert not is_relevant(section("a", "Title > A"), Gold(document="a", pages=(1,)))
    assert is_relevant(Located("a", 4, None, None), Gold(document="a", pages=(4,)))


def test_sections_match_exactly_below_the_title() -> None:
    gold = Gold(document="d", section=("Code Lay-out", "Indentation"))

    assert is_relevant(section("d", "PEP 8 > Code Lay-out > Indentation"), gold)
    assert not is_relevant(section("d", "PEP 8 > Code Lay-out"), gold)  # the parent
    assert not is_relevant(section("d", "PEP 8 > Code Lay-out > Indentation > More"), gold)
    assert not is_relevant(section("d", "Code Lay-out > Indentation"), gold)  # no title
    assert not is_relevant(section("e", "PEP 8 > Code Lay-out > Indentation"), gold)
    assert not is_relevant(pdf("d", 1), gold)


def test_section_below_title() -> None:
    assert section_below_title("T > A > B") == ("A", "B")
    assert section_below_title("T") == ()
    assert section_below_title(None) == ()
    assert section_below_title("") == ()


# --- scoring one question -----------------------------------------------------------------------


def test_one_fact_found_at_rank_three() -> None:
    q = question([{"document": "a", "pages": [7]}])

    score = score_question(q, [pdf("a", 1), pdf("b", 7), pdf("a", 7), pdf("a", 7)])

    assert score.fact_ranks == (3,)
    assert score.first_relevant_rank == 3
    assert score.reciprocal_rank == pytest.approx(1 / 3)
    assert score.recall_at(2) == 0
    assert score.recall_at(3) == 1
    assert score.recall_at(10) == 1


def test_nothing_relevant_returned() -> None:
    score = score_question(question([{"document": "a", "pages": [7]}]), [pdf("a", 1)])

    assert score.fact_ranks == (None,)
    assert score.first_relevant_rank is None
    assert score.reciprocal_rank == 0
    assert score.recall_at(10) == 0
    assert score_question(question([{"document": "a", "pages": [7]}]), []).recall_at(5) == 0


def test_alternative_places_count_as_one_fact() -> None:
    q = question([{"document": "a", "pages": [7]}, {"document": "b", "pages": [2]}])

    score = score_question(q, [pdf("b", 2), pdf("a", 7)])

    assert score.facts == 1
    assert score.fact_ranks == (1,)
    assert score.recall_at(1) == 1


def test_multi_hop_recall_counts_each_fact() -> None:
    q = question(
        [
            {"fact": 1, "document": "a", "pages": [7]},
            {"fact": 2, "document": "d", "section": ["X"]},
        ],
        type_="multi_hop",
    )

    score = score_question(q, [pdf("z", 1), section("d", "T > X"), pdf("a", 1), pdf("a", 7)])

    assert score.facts == 2
    assert score.fact_ranks == (4, 2)
    assert score.first_relevant_rank == 2
    assert score.recall_at(1) == 0
    assert score.recall_at(3) == 0.5
    assert score.recall_at(4) == 1


def test_unanswerable_questions_are_not_scored() -> None:
    q = EvalQuestion.model_validate(
        {
            "id": "q09",
            "type": "unanswerable",
            "question": "What is not in the corpus?",
            "answer": None,
            "gold": [],
            "evidence": [],
            "note": "Nothing.",
        }
    )

    with pytest.raises(ValueError, match="q09 has no gold"):
        score_question(q, [pdf("a", 1)])


# --- the summary --------------------------------------------------------------------------------


def test_summary_averages_recall_and_reciprocal_rank() -> None:
    one = question([{"document": "a", "pages": [1]}])
    scores = [
        score_question(one, [pdf("a", 1)]),  # rank 1
        score_question(one, [pdf("x", 1)] * 6 + [pdf("a", 1)]),  # rank 7
        score_question(one, []),  # missed
    ]

    summary = summarise(scores, ks=(5, 10))

    assert summary.questions == 3
    assert summary.recall[5] == pytest.approx(1 / 3)
    assert summary.recall[10] == pytest.approx(2 / 3)
    assert summary.mrr == pytest.approx((1 + 1 / 7 + 0) / 3)


def test_an_empty_summary_is_zero() -> None:
    summary = summarise([], ks=(5,))

    assert (summary.questions, summary.recall, summary.mrr) == (0, {5: 0.0}, 0.0)


def test_percentiles_are_measured_values() -> None:
    values = [float(v) for v in range(1, 101)]  # 1 … 100

    assert percentile(values, 50) == 50
    assert percentile(values, 95) == 95
    assert percentile(values, 99) == 99
    assert percentile(values, 100) == 100
    assert percentile([3.0, 1.0, 2.0], 50) == 2  # sorted first
    assert percentile([7.0], 99) == 7
    with pytest.raises(ValueError, match="no values"):
        percentile([], 50)
    with pytest.raises(ValueError, match="p must be"):
        percentile([1.0], 0)
