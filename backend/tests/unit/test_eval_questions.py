"""The evaluation question set (TASK-14.02): its shape, its labels, and the evidence check."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.rag.evaluation.questions import (
    DocumentText,
    EvalQuestion,
    QuestionType,
    load_questions,
    missing_evidence,
    normalise,
)
from scripts import eval_corpus
from scripts.eval_questions import QUESTIONS, corpus_text


@pytest.fixture(scope="module")
def questions() -> list[EvalQuestion]:
    return load_questions(QUESTIONS)


def test_the_set_meets_the_plan(questions: list[EvalQuestion]) -> None:
    """≥ 40 questions: factual, multi-hop, keyword/ID, paraphrase, ≥ 5 unanswerable."""
    counts = Counter(q.type for q in questions)

    assert len(questions) >= 40
    assert set(counts) == set(QuestionType)
    assert counts[QuestionType.UNANSWERABLE] >= 5
    assert min(counts.values()) >= 5


def test_labels_point_at_documents_of_the_corpus(questions: list[EvalQuestion]) -> None:
    documents = {
        d["id"]: d
        for d in json.loads(eval_corpus.MANIFEST.read_text(encoding="utf-8"))["documents"]
    }

    for question in questions:
        for gold in question.gold:
            document = documents[gold.document]
            if document["format"] == "pdf":
                assert gold.pages is not None, question.id
                assert max(gold.pages) <= document["pages"], question.id
            else:
                assert gold.section is not None, question.id  # no pages outside PDFs


def test_every_document_is_asked_about(questions: list[EvalQuestion]) -> None:
    manifest = json.loads(eval_corpus.MANIFEST.read_text(encoding="utf-8"))
    asked = {gold.document for q in questions for gold in q.gold}

    assert asked == {d["id"] for d in manifest["documents"]}


def test_questions_are_not_repeated(questions: list[EvalQuestion]) -> None:
    texts = [normalise(q.question) for q in questions]

    assert len(set(texts)) == len(texts)


# --- the rules each line must follow ------------------------------------------------------------


def line(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "q01",
        "type": "factual",
        "question": "What is the answer here?",
        "answer": "Forty-two.",
        "gold": [{"document": "doc", "pages": [3, 4]}],
        "evidence": [{"document": "doc", "page": 4, "text": "the answer is 42"}],
    }
    return base | changes


HOP: dict[str, Any] = {
    "type": "multi_hop",
    "gold": [
        {"fact": 1, "document": "doc", "pages": [4]},
        {"fact": 2, "document": "doc", "section": ["A"]},
    ],
    "evidence": [
        {"document": "doc", "page": 4, "text": "the answer is 42"},
        {"document": "doc", "section": ["A"], "text": "and the second fact"},
    ],
}
NONE: dict[str, Any] = {"answer": None, "gold": [], "evidence": []}


# Each case breaks exactly one rule: the rest of the line is valid.
@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"gold": []}, id="answerable-without-gold"),
        pytest.param({"evidence": []}, id="answerable-without-evidence"),
        pytest.param({"answer": None}, id="answerable-without-answer"),
        pytest.param({"answer": ""}, id="answerable-with-empty-answer"),
        pytest.param(
            {"evidence": [{"document": "doc", "page": 5, "text": "the answer is 42"}]},
            id="evidence-on-a-page-outside-gold",
        ),
        pytest.param(
            {"evidence": [{"document": "other", "page": 4, "text": "the answer is 42"}]},
            id="evidence-in-another-document",
        ),
        pytest.param(
            {
                "evidence": [
                    {"document": "doc", "page": 4, "text": "the answer is 42"},
                    {"document": "doc", "page": 9, "text": "a stray quotation"},
                ]
            },
            id="one-of-two-evidence-phrases-outside-gold",
        ),
        pytest.param({"gold": [{"document": "doc", "pages": [0, 4]}]}, id="page-zero"),
        pytest.param(
            {"gold": [{"document": "doc", "pages": []}, {"document": "doc", "pages": [4]}]},
            id="no-pages",
        ),
        pytest.param(
            {"gold": [{"document": "doc", "pages": [4], "section": ["A"]}]}, id="pages-and-section"
        ),
        pytest.param(
            {"gold": [{"document": "doc"}, {"document": "doc", "pages": [4]}]}, id="no-location"
        ),
        pytest.param(
            {"gold": [{"document": "doc", "section": []}, {"document": "doc", "pages": [4]}]},
            id="empty-section",
        ),
        pytest.param(
            {
                "evidence": [
                    {"document": "doc", "page": 4, "section": ["A"], "text": "the answer is 42"}
                ]
            },
            id="evidence-on-a-page-and-in-a-section",
        ),
        pytest.param(
            {"evidence": [{"document": "doc", "page": 4, "text": "short"}]}, id="evidence-too-short"
        ),
        pytest.param(
            {"type": "unanswerable", "note": "Not there.", "answer": None, "evidence": []},
            id="unanswerable-with-gold",
        ),
        pytest.param(
            {"type": "unanswerable", "note": "Not there.", "answer": None, "gold": []},
            id="unanswerable-with-evidence",
        ),
        pytest.param(
            {"type": "unanswerable", "note": "Not there.", "gold": [], "evidence": []},
            id="unanswerable-with-answer",
        ),
        pytest.param({"type": "unanswerable", **NONE}, id="unanswerable-without-a-reason"),
        pytest.param({"type": "opinion"}, id="unknown-type"),
        pytest.param({"id": "7"}, id="bad-id"),
        pytest.param({"extra": 1}, id="unknown-field"),
        pytest.param({"gold": [{"fact": 0, "document": "doc", "pages": [4]}]}, id="fact-zero"),
        pytest.param({**HOP, "type": "factual"}, id="two-facts-but-not-multi-hop"),
        pytest.param({"type": "multi_hop"}, id="multi-hop-with-one-fact"),
        pytest.param(
            {**HOP, "gold": [HOP["gold"][0], {**HOP["gold"][1], "fact": 3}]}, id="facts-with-a-gap"
        ),
        pytest.param({**HOP, "evidence": HOP["evidence"][:1]}, id="a-fact-without-evidence"),
    ],
)
def test_malformed_lines_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        EvalQuestion.model_validate(line(**changes))


def test_well_formed_lines_are_accepted() -> None:
    EvalQuestion.model_validate(line())
    EvalQuestion.model_validate(
        line(
            gold=[{"document": "doc", "section": ["A", "B"]}],
            evidence=[{"document": "doc", "section": ["A", "B"], "text": "the answer is 42"}],
        )
    )
    EvalQuestion.model_validate(
        line(type="unanswerable", answer=None, gold=[], evidence=[], note="Not in the corpus.")
    )
    EvalQuestion.model_validate(line(**HOP))
    EvalQuestion.model_validate(  # the same fact found in either of two documents
        line(gold=[{"document": "doc", "pages": [4]}, {"document": "other", "pages": [9]}])
    )


def test_a_bad_line_or_a_duplicate_id_is_named(tmp_path: Path) -> None:
    path = tmp_path / "q.jsonl"
    path.write_text(json.dumps(line()) + "\n\n" + json.dumps(line(answer=None)) + "\n")
    with pytest.raises(ValueError, match=r"q\.jsonl line 3"):
        load_questions(path)

    path.write_text(json.dumps(line()) + "\n" + json.dumps(line()) + "\n")
    with pytest.raises(ValueError, match="duplicate ids"):
        load_questions(path)


# --- the evidence check -------------------------------------------------------------------------


def test_evidence_is_found_across_line_breaks_and_case() -> None:
    question = EvalQuestion.model_validate(line())
    corpus: dict[str, DocumentText] = {"doc": {4: "Page four.\nTHE ANSWER\n   is 42, as stated."}}

    assert missing_evidence([question], corpus) == []


def test_evidence_on_the_wrong_page_is_reported() -> None:
    question = EvalQuestion.model_validate(line())
    corpus: dict[str, DocumentText] = {"doc": {3: "the answer is 42", 4: "something else"}}

    assert missing_evidence([question], corpus) == ["q01: 'the answer is 42' is not in doc 4"]


def test_unknown_documents_and_locations_are_reported() -> None:
    question = EvalQuestion.model_validate(
        line(
            gold=[{"document": "doc", "section": ["A"]}],
            evidence=[{"document": "doc", "section": ["A"], "text": "the answer is 42"}],
        )
    )

    assert missing_evidence([question], {}) == [
        "q01: unknown document doc",
        "q01: unknown document doc",
    ]
    assert missing_evidence([question], {"doc": {("B",): "the answer is 42"}}) == [
        "q01: doc has no ('A',)"
    ]


@pytest.mark.eval
@pytest.mark.skipif(
    not all(
        (eval_corpus.CORPUS / d["file"]).is_file()
        for d in json.loads(eval_corpus.MANIFEST.read_text(encoding="utf-8"))["documents"]
    ),
    reason="corpus not built (uv run python -m scripts.eval_corpus)",
)
def test_every_label_is_backed_by_the_extracted_text(questions: list[EvalQuestion]) -> None:
    assert missing_evidence(questions, corpus_text()) == []
