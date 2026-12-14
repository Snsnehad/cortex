"""The evaluation question set (TASK-14.02): ``eval/questions.jsonl``, one question per line.

Each answerable question names where the answer is (``gold``: a document and the pages that
answer it, or for documents without pages its section path below the document title) and
quotes short ``evidence`` phrases with their exact location. Gold entries with the same
``fact`` number are alternative places for one fact (the same rule stated in two documents);
a multi-hop question needs facts 1, 2, … each found somewhere. The evidence is what makes a label
checkable: :func:`missing_evidence` looks each phrase up in the text Cortex extracts, so a
label pointing at the wrong page fails instead of silently skewing Recall@k.

Pages are the PDF's physical pages counted from 1, as Cortex records them on chunks and shows in
citations, not the numbers printed on the pages.
"""

import json
import re
from collections.abc import Iterable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class QuestionType(StrEnum):
    FACTUAL = "factual"
    KEYWORD = "keyword"  # an identifier, form number or exact term
    PARAPHRASE = "paraphrase"  # little wording in common with the answer
    MULTI_HOP = "multi_hop"  # two or more facts, possibly from different places
    UNANSWERABLE = "unanswerable"  # the corpus does not contain the answer


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Gold(_Strict):
    """One place that answers the question (or one fact of it): any of ``pages``, or the
    section ``section``."""

    fact: int = Field(default=1, ge=1)
    document: str
    pages: tuple[int, ...] | None = None
    section: tuple[str, ...] | None = None

    @model_validator(mode="after")
    def _one_kind_of_location(self) -> Self:
        if (self.pages is None) == (self.section is None):
            raise ValueError("give either pages or section")
        if self.pages is not None and (not self.pages or min(self.pages) < 1):
            raise ValueError("pages are counted from 1")
        if self.section is not None and not self.section:
            raise ValueError("an empty section path")
        return self


class Evidence(_Strict):
    document: str
    page: int | None = Field(default=None, ge=1)
    section: tuple[str, ...] | None = None
    text: str = Field(min_length=8)

    @model_validator(mode="after")
    def _one_kind_of_location(self) -> Self:
        if (self.page is None) == (self.section is None):
            raise ValueError("give either page or section")
        return self

    @property
    def location(self) -> int | tuple[str, ...]:
        return self.page if self.page is not None else self.section or ()


class EvalQuestion(_Strict):
    id: str = Field(pattern=r"^q\d{2,}$")
    type: QuestionType
    question: str = Field(min_length=10)
    answer: str | None
    gold: tuple[Gold, ...]
    evidence: tuple[Evidence, ...]
    note: str | None = None

    @model_validator(mode="after")
    def _labels_fit_the_type(self) -> Self:
        if self.type is QuestionType.UNANSWERABLE:
            if self.gold or self.evidence or self.answer is not None:
                raise ValueError("an unanswerable question has no answer, gold or evidence")
            if not self.note:
                raise ValueError("say why the corpus cannot answer it")
            return self
        if not self.gold or not self.evidence or not self.answer:
            raise ValueError("an answerable question needs an answer, gold and evidence")
        for item in self.evidence:
            if not any(_covers(gold, item) for gold in self.gold):
                raise ValueError(f"evidence outside the gold locations: {item.text!r}")
        facts = sorted({gold.fact for gold in self.gold})
        if facts != list(range(1, len(facts) + 1)):
            raise ValueError("facts are numbered 1, 2, … without gaps")
        if (len(facts) > 1) != (self.type is QuestionType.MULTI_HOP):
            raise ValueError("a multi-hop question, and only one, has two or more facts")
        for fact in facts:
            places = [gold for gold in self.gold if gold.fact == fact]
            if not any(_covers(gold, item) for gold in places for item in self.evidence):
                raise ValueError(f"fact {fact} has no evidence")
        return self


def _covers(gold: Gold, evidence: Evidence) -> bool:
    if gold.document != evidence.document:
        return False
    if gold.pages is not None:
        return evidence.page in gold.pages
    return gold.section == evidence.section


def load_questions(path: Path) -> list[EvalQuestion]:
    """Parse and check the file; an error names the line."""
    questions: list[EvalQuestion] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            questions.append(EvalQuestion.model_validate(json.loads(line)))
        except ValueError as error:
            raise ValueError(f"{path.name} line {number}: {error}") from error
    ids = [q.id for q in questions]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path.name}: duplicate ids")
    return questions


# The extracted text of each document, by page (PDF) or by section path below the title.
DocumentText = Mapping[int | tuple[str, ...], str]

_SPACE = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Whitespace collapsed and case folded: PDF line breaks must not decide a match."""
    return _SPACE.sub(" ", text).strip().casefold()


def missing_evidence(
    questions: Iterable[EvalQuestion], corpus: Mapping[str, DocumentText]
) -> list[str]:
    """Every evidence phrase not found at its location, as readable lines (empty: all found).
    Unknown documents and locations are reported too."""
    problems: list[str] = []
    for question in questions:
        for gold in question.gold:
            if gold.document not in corpus:
                problems.append(f"{question.id}: unknown document {gold.document}")
        for item in question.evidence:
            document = corpus.get(item.document)
            if document is None:
                problems.append(f"{question.id}: unknown document {item.document}")
                continue
            text = document.get(item.location)
            if text is None:
                problems.append(f"{question.id}: {item.document} has no {item.location!r}")
            elif normalise(item.text) not in normalise(text):
                problems.append(
                    f"{question.id}: {item.text!r} is not in {item.document} {item.location!r}"
                )
    return problems
