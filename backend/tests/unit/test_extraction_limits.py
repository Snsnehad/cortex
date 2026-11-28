"""Extraction limits: pages, characters and time, checked while extracting (TASK-06.07)."""

import io
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from pypdf import PageObject

from app.rag.ingestion import clean as clean_module
from app.rag.ingestion import parsed as parsed_module
from app.rag.ingestion import pipeline
from app.rag.ingestion.docx import DocxParser
from app.rag.ingestion.parsed import (
    EXTRACTION_TIMEOUT,
    TEXT_TOO_LONG,
    TOO_MANY_PAGES,
    ExtractionBudget,
    ExtractionError,
    ExtractionLimits,
    Parser,
)
from app.rag.ingestion.pdf import PdfParser
from app.rag.ingestion.text import MarkdownParser, PlainTextParser
from app.uploads.detect import TEXT_MIME
from tests.unit.test_docx_parser import make_docx, p
from tests.unit.test_pdf_parser import make_pdf

NL = chr(10)


class Clock:
    """A clock that advances ``step`` seconds every time it is read."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step
        self.reads = 0

    def __call__(self) -> float:
        self.reads += 1
        self.now += self.step
        return self.now


def failure(parser: Parser, data: bytes) -> ExtractionError:
    with pytest.raises(ExtractionError) as caught:
        parser.parse(io.BytesIO(data))
    return caught.value


def pdf_pages(count: int, lines: int = 5) -> bytes:
    return make_pdf(
        [
            [(72, 700 - 20 * i, f"Page {n} line {i} text.") for i in range(lines)]
            for n in range(count)
        ]
    )


# --- the budget itself ----------------------------------------------------------------------


def test_no_limits_means_no_errors() -> None:
    budget = ExtractionBudget()
    budget.pages(10**6)
    budget.text(10**9)
    budget.tick()


def test_pages_up_to_the_limit_are_fine() -> None:
    budget = ExtractionBudget(ExtractionLimits(max_pages=3))
    budget.pages(3)
    with pytest.raises(ExtractionError) as caught:
        budget.pages(4)
    assert caught.value.code == TOO_MANY_PAGES
    assert "4 pages" in caught.value.message
    assert "at most 3" in caught.value.message


def test_characters_add_up_across_calls() -> None:
    budget = ExtractionBudget(ExtractionLimits(max_characters=10))
    budget.text(6)
    budget.text(4)  # exactly 10: fine
    with pytest.raises(ExtractionError) as caught:
        budget.text(1)
    assert caught.value.code == TEXT_TOO_LONG


def test_time_runs_from_the_budgets_creation() -> None:
    clock = Clock(step=1.0)
    budget = ExtractionBudget(ExtractionLimits(max_seconds=3), clock=clock)  # deadline 1 + 3
    budget.tick()  # 2
    budget.tick()  # 3
    budget.tick()  # 4: at the deadline, still fine
    with pytest.raises(ExtractionError) as caught:
        budget.tick()  # 5
    assert caught.value.code == EXTRACTION_TIMEOUT
    assert "3 seconds" in caught.value.message


def test_adding_text_also_checks_the_time() -> None:
    budget = ExtractionBudget(ExtractionLimits(max_seconds=1), clock=Clock(step=5.0))
    with pytest.raises(ExtractionError) as caught:
        budget.text(1)
    assert caught.value.code == EXTRACTION_TIMEOUT


# --- PDF ------------------------------------------------------------------------------------


def test_a_pdf_with_too_many_pages_is_refused_before_any_page_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    real: Callable[..., str] = PageObject.extract_text

    def counting(self: PageObject, *args: object, **kwargs: object) -> str:
        calls.append(1)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PageObject, "extract_text", counting)
    budget = ExtractionBudget(ExtractionLimits(max_pages=2))

    error = failure(PdfParser(budget), pdf_pages(3))

    assert error.code == TOO_MANY_PAGES
    assert calls == []
    PdfParser(ExtractionBudget(ExtractionLimits(max_pages=3))).parse(io.BytesIO(pdf_pages(3)))


def test_pdf_text_over_the_limit_stops_reading_early() -> None:
    budget = ExtractionBudget(ExtractionLimits(max_characters=200))

    error = failure(PdfParser(budget), pdf_pages(20))

    assert error.code == TEXT_TOO_LONG
    assert budget.characters < 400  # stopped after the page that crossed the limit


def test_a_slow_pdf_times_out_between_pages() -> None:
    clock = Clock(step=1.0)
    budget = ExtractionBudget(ExtractionLimits(max_seconds=4), clock=clock)

    error = failure(PdfParser(budget), pdf_pages(20))

    assert error.code == EXTRACTION_TIMEOUT
    assert clock.reads < 10  # did not go on through all 20 pages


def test_pages_that_cannot_be_read_still_count_against_the_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing page produces no text (so no character check); the time is checked anyway."""

    def broken(self: PageObject, *args: object, **kwargs: object) -> str:
        raise ValueError("damaged content stream")

    monkeypatch.setattr(PageObject, "extract_text", broken)
    budget = ExtractionBudget(ExtractionLimits(max_seconds=4), clock=Clock(step=1.0))

    error = failure(PdfParser(budget), pdf_pages(20))

    assert error.code == EXTRACTION_TIMEOUT  # not PDF_INVALID after reading all 20


# --- Word -----------------------------------------------------------------------------------


def docx_paragraphs(count: int) -> bytes:
    return make_docx("".join(p(f"Paragraph {i} has some words in it.") for i in range(count)))


def test_word_text_over_the_limit_stops_reading_early() -> None:
    budget = ExtractionBudget(ExtractionLimits(max_characters=300))

    error = failure(DocxParser(budget), docx_paragraphs(500))

    assert error.code == TEXT_TOO_LONG
    assert budget.characters < 400


def test_a_word_table_counts_too() -> None:
    cells = "".join(f"<w:tr><w:tc>{p('cell text ' * 10)}</w:tc></w:tr>" for _ in range(20))
    budget = ExtractionBudget(ExtractionLimits(max_characters=500))

    error = failure(DocxParser(budget), make_docx(f"<w:tbl>{cells}</w:tbl>"))

    assert error.code == TEXT_TOO_LONG


def test_a_slow_word_document_times_out() -> None:
    clock = Clock(step=1.0)
    budget = ExtractionBudget(ExtractionLimits(max_seconds=5), clock=clock)

    error = failure(DocxParser(budget), docx_paragraphs(500))

    assert error.code == EXTRACTION_TIMEOUT
    assert clock.reads < 20


# --- text and Markdown ----------------------------------------------------------------------


@pytest.mark.parametrize("parser_class", [PlainTextParser, MarkdownParser])
def test_text_over_the_limit_stops_reading_early(parser_class: type[Parser]) -> None:
    budget = ExtractionBudget(ExtractionLimits(max_characters=1000))
    data = (NL.join(f"Line {i} of a very long file." for i in range(100_000))).encode()

    error = failure(parser_class(budget), data)  # type: ignore[call-arg]

    assert error.code == TEXT_TOO_LONG
    assert budget.characters < 1100


@pytest.mark.parametrize("parser_class", [PlainTextParser, MarkdownParser])
def test_slow_text_times_out(parser_class: type[Parser]) -> None:
    clock = Clock(step=1.0)
    budget = ExtractionBudget(ExtractionLimits(max_seconds=10), clock=clock)
    data = (NL.join(f"Line {i}." for i in range(10_000))).encode()

    error = failure(parser_class(budget), data)  # type: ignore[call-arg]

    assert error.code == EXTRACTION_TIMEOUT
    assert clock.reads < 30


def test_text_within_the_limits_is_unaffected() -> None:
    limits = ExtractionLimits(max_pages=1, max_characters=100, max_seconds=60)
    parsed = PlainTextParser(ExtractionBudget(limits)).parse(io.BytesIO(b"Small file.\n"))
    assert parsed.blocks[0].text == "Small file."


# --- the pipeline ---------------------------------------------------------------------------


def test_the_pipeline_passes_its_limits_to_the_parser() -> None:
    limits = ExtractionLimits(max_characters=50)
    with pytest.raises(ExtractionError) as caught:
        pipeline.extract(io.BytesIO(b"x" * 100), TEXT_MIME, limits)
    assert caught.value.code == TEXT_TOO_LONG


def test_cleaning_counts_towards_the_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parsing finishes in time; the clock then jumps while cleaning: the check after
    cleaning must catch it."""
    clock = Clock(step=0.0)
    monkeypatch.setattr(parsed_module, "time", SimpleNamespace(monotonic=clock))
    real_clean = clean_module.clean_document

    def slow_clean(document: object) -> object:
        clock.now += 100
        return real_clean(document)  # type: ignore[arg-type]

    monkeypatch.setattr(pipeline, "clean_document", slow_clean)

    with pytest.raises(ExtractionError) as caught:
        pipeline.extract(io.BytesIO(b"Fine text.\n"), TEXT_MIME, ExtractionLimits(max_seconds=10))
    assert caught.value.code == EXTRACTION_TIMEOUT
