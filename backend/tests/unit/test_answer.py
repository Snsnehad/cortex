"""The answer generator and citation mapper (TASK-10.04), with the scripted fake LLM."""

import random
import re
import uuid
from collections.abc import Sequence
from dataclasses import replace

import pytest
from sqlalchemy import String

from app.models.conversation import MessageCitation
from app.rag.generation.answer import (
    SNIPPET_CHARS,
    Answer,
    AnswerGenerator,
    AnswerStatus,
    map_citations,
    snippet,
)
from app.rag.generation.context import BuiltContext, ContextBuilder
from app.rag.generation.prompts import NOT_FOUND_ANSWER
from app.rag.llm import ChatMessage, Completion, FakeLLM, LLMRequestError, LLMUnavailableError
from app.rag.retrieval.hydrate import RetrievedChunk

pytestmark = pytest.mark.anyio

QUESTION = "How many vacation days do I get, and when is payday?"


def chunk(
    n: int,
    text: str,
    score: float,
    *,
    filename: str = "handbook.pdf",
    pages: tuple[int | None, int | None] = (3, 4),
    section: str | None = "Leave",
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.UUID(int=n),
        score=score,
        document_id=uuid.UUID(int=100 + n),
        knowledge_base_id=uuid.UUID(int=200),
        chunk_index=n,
        text=text,
        token_count=len(text.split()),
        page_start=pages[0],
        page_end=pages[1],
        section_path=section,
        document_filename=filename,
    )


VACATION = chunk(1, "Full-time employees receive twenty-five days of paid vacation.", 0.9)
PAYDAY = chunk(
    2,
    "Salaries are paid on the last working day.",
    0.7,
    filename="payroll.docx",
    pages=(None, None),
)
BONUS = chunk(3, "Bonuses are paid in March.", 0.5, section=None, pages=(7, 7))
CHUNKS = [VACATION, PAYDAY, BONUS]


def context(chunks: Sequence[RetrievedChunk] = CHUNKS) -> BuiltContext:
    return ContextBuilder(budget=6000).build(chunks)


def generator(llm: FakeLLM, **options: object) -> AnswerGenerator:
    return AnswerGenerator(llm, ContextBuilder(budget=6000), **options)  # type: ignore[arg-type]


# --- the citation mapper --------------------------------------------------------------------


def test_supplied_markers_become_citations_with_everything_the_ui_shows() -> None:
    mapped = map_citations("You get 25 days [S1]. Payday is the last working day [S2].", context())

    assert mapped.text == "You get 25 days [S1]. Payday is the last working day [S2]."
    assert mapped.status is AnswerStatus.ANSWERED
    assert [c.marker for c in mapped.citations] == [1, 2]
    first, second = mapped.citations
    assert (first.chunk_id, first.document_id, first.knowledge_base_id) == (
        VACATION.chunk_id,
        VACATION.document_id,
        VACATION.knowledge_base_id,
    )
    assert (first.document_filename, first.page_start, first.page_end, first.section_path) == (
        "handbook.pdf",
        3,
        4,
        "Leave",
    )
    assert first.snippet == VACATION.text
    assert first.relevance_score == 0.9
    assert (second.document_filename, second.page_start, second.page_end) == (
        "payroll.docx",
        None,
        None,
    )
    assert (mapped.dropped_markers, mapped.no_valid_citations) == ([], False)


def test_a_fabricated_marker_is_dropped_from_the_text_and_never_cited() -> None:
    mapped = map_citations("Bonuses double in May [S9]. You get 25 days [S1].", context())

    assert mapped.text == "Bonuses double in May. You get 25 days [S1]."
    assert [c.marker for c in mapped.citations] == [1]
    assert mapped.dropped_markers == ["S9"]


def test_grouped_and_loosely_written_markers_are_normalised() -> None:
    mapped = map_citations("Both apply [S1, S3]; see also [s 2] and [S1; S9; S1].", context())

    assert mapped.text == "Both apply [S1][S3]; see also [S2] and [S1]."
    assert [c.marker for c in mapped.citations] == [1, 3, 2]  # order of first appearance
    assert mapped.dropped_markers == ["S9"]


def test_a_leading_zero_names_the_same_source() -> None:
    mapped = map_citations("Twenty-five days [S01].", context())
    assert (mapped.text, [c.marker for c in mapped.citations]) == ("Twenty-five days [S1].", [1])


def test_a_source_cited_many_times_is_one_citation() -> None:
    mapped = map_citations("A [S2]. B [S2]. C [S2][S2].", context())
    assert [c.marker for c in mapped.citations] == [2]
    assert mapped.text == "A [S2]. B [S2]. C [S2]."  # repeats within one run collapse


def test_an_answer_without_valid_citations_is_flagged() -> None:
    uncited = map_citations("You get twenty-five days.", context())
    only_forged = map_citations("You get twenty-five days [S7].", context())

    assert uncited.no_valid_citations
    assert (only_forged.no_valid_citations, only_forged.text) == (True, "You get twenty-five days.")


def test_text_that_only_looks_like_a_marker_is_left_alone() -> None:
    text = "See section [2], array[S] and [Sx1] or [S1 and S2]."
    mapped = map_citations(text, context())
    assert (mapped.text, mapped.citations, mapped.dropped_markers) == (text, [], [])


@pytest.mark.parametrize(
    "reply",
    [
        NOT_FOUND_ANSWER,
        f"  {NOT_FOUND_ANSWER}\n",
        f'"{NOT_FOUND_ANSWER}"',
        NOT_FOUND_ANSWER.rstrip(".").upper(),
    ],
)
def test_the_not_found_sentence_is_recognised_and_stored_exactly(reply: str) -> None:
    mapped = map_citations(reply, context())
    assert (mapped.text, mapped.status, mapped.citations) == (
        NOT_FOUND_ANSWER,
        AnswerStatus.NOT_FOUND,
        [],
    )
    assert not mapped.no_valid_citations  # an honest "not found" is not an ungrounded answer


def test_a_longer_answer_that_mentions_the_sentence_is_an_answer() -> None:
    mapped = map_citations(f"{NOT_FOUND_ANSWER} But bonuses are paid in March [S3].", context())
    assert mapped.status is AnswerStatus.ANSWERED
    assert [c.marker for c in mapped.citations] == [3]


def column_length(name: str) -> int:
    column_type = MessageCitation.__table__.c[name].type
    assert isinstance(column_type, String)
    assert column_type.length is not None
    return column_type.length


def test_citations_fit_their_columns() -> None:
    huge = chunk(
        4,
        "word " * 2000,
        0.4,
        filename="f" * 400 + ".pdf",
        section="s" * 3000,
        pages=(None, 9),
    )
    [cited] = map_citations("Yes [S1].", context([huge])).citations

    assert len(cited.document_filename) == column_length("document_filename") == 255
    assert cited.section_path is not None
    assert len(cited.section_path) == column_length("section_path") == 1000
    assert len(cited.snippet) <= SNIPPET_CHARS < column_length("snippet")
    assert (cited.page_start, cited.page_end) == (None, None)  # no end without a start


# --- snippets -------------------------------------------------------------------------------


def test_a_snippet_is_one_line_cut_at_a_word_boundary() -> None:
    text = "Line one\n\nline   two " + " ".join(f"word{i}" for i in range(200))
    cut = snippet(text, limit=60)
    assert len(cut) <= 60
    assert cut.endswith("…")
    assert "\n" not in cut
    assert cut.startswith("Line one line two word0")
    assert cut[:-1].split()[-1].startswith("word")  # no half word
    assert snippet("short   text") == "short text"


def test_a_snippet_of_one_long_word_is_still_capped() -> None:
    assert len(snippet("x" * 1000, limit=50)) == 50


# --- the generator --------------------------------------------------------------------------


async def test_a_grounded_answer_end_to_end() -> None:
    llm = FakeLLM(["You get 25 days [S1] and are paid on the last working day [S2][S9]."])

    answer = await generator(llm, max_tokens=200, temperature=0.0).answer(QUESTION, CHUNKS)

    assert answer.text == "You get 25 days [S1] and are paid on the last working day [S2]."
    assert answer.status is AnswerStatus.ANSWERED
    assert [c.marker for c in answer.citations] == [1, 2]
    assert answer.dropped_markers == ["S9"]
    assert (answer.sources, answer.model, answer.prompt_version) == (3, "fake-llm", "answer-v1")
    assert answer.usage is not None
    assert (answer.truncated, answer.no_valid_citations) == (False, False)
    [call] = llm.calls
    assert (call.max_tokens, call.temperature, call.streamed) == (200, 0.0, False)
    system, user = call.messages
    assert system.role == "system"
    assert '<source id="S3"' in user.content
    assert user.content.endswith(f"Question: {QUESTION}")


async def test_no_sources_means_not_found_without_calling_the_model() -> None:
    llm = FakeLLM()

    answer = await generator(llm).answer(QUESTION, [])

    assert answer == Answer(
        text=NOT_FOUND_ANSWER,
        status=AnswerStatus.NOT_FOUND,
        citations=[],
        dropped_markers=[],
        no_valid_citations=False,
        sources=0,
    )
    assert llm.calls == []


async def test_sources_that_do_not_fit_the_budget_are_reported() -> None:
    llm = FakeLLM()
    tiny = AnswerGenerator(llm, ContextBuilder(budget=1))
    answer = await tiny.answer(QUESTION, CHUNKS)
    assert answer.status is AnswerStatus.NOT_FOUND
    assert answer.omitted == [c.chunk_id for c in CHUNKS]
    assert llm.calls == []


async def test_the_model_saying_not_found_is_a_not_found_answer() -> None:
    answer = await generator(FakeLLM([NOT_FOUND_ANSWER])).answer(QUESTION, CHUNKS)
    assert (answer.status, answer.text, answer.citations) == (
        AnswerStatus.NOT_FOUND,
        NOT_FOUND_ANSWER,
        [],
    )
    assert answer.model == "fake-llm"  # the model was asked


async def test_an_uncited_answer_is_flagged() -> None:
    answer = await generator(FakeLLM(["Probably 30 days."])).answer(QUESTION, CHUNKS)
    assert answer.no_valid_citations
    assert answer.status is AnswerStatus.ANSWERED


async def test_a_cut_answer_is_marked_truncated() -> None:
    llm = FakeLLM(["You get 25 days [S1] and"], finish_reason="length")
    assert (await generator(llm).answer(QUESTION, CHUNKS)).truncated


@pytest.mark.parametrize("reply", ["", "   \n "])
async def test_an_empty_reply_is_a_failure_not_a_not_found(reply: str) -> None:
    with pytest.raises(LLMUnavailableError, match="empty"):
        await generator(FakeLLM([reply])).answer(QUESTION, CHUNKS)


@pytest.mark.parametrize("error", [LLMUnavailableError("down"), LLMRequestError("bad key")])
async def test_model_failures_propagate(error: Exception) -> None:
    with pytest.raises(type(error)):
        await generator(FakeLLM([error])).answer(QUESTION, CHUNKS)


async def test_the_model_sees_the_sources_in_score_order() -> None:
    llm = FakeLLM()
    await generator(llm).answer(QUESTION, [BONUS, VACATION, PAYDAY])

    user = llm.calls[0].messages[1].content
    order = re.findall(r'<source id="(S\d+)" file="([^"]+)"', user)
    assert order == [("S1", "handbook.pdf"), ("S2", "payroll.docx"), ("S3", "handbook.pdf")]


# --- properties -----------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(200))
def test_random_answers_only_ever_cite_supplied_sources(seed: int) -> None:
    rng = random.Random(seed)
    supplied = rng.randint(0, 5)
    chunks = [chunk(i + 1, f"passage {i}", 1.0 - i / 10) for i in range(supplied)]
    built = context(chunks)
    pieces: list[str] = []
    for _ in range(rng.randint(0, 12)):
        labels = [f"S{rng.randint(0, 9)}" for _ in range(rng.randint(1, 3))]
        style = rng.choice(["[{}]", "[{}] ", " [ {} ]", "[{}],"])
        pieces.append(rng.choice(["Claim.", "Another claim", "x"]))
        pieces.append(style.format(", ".join(labels)))
    text = " ".join(pieces) or "Plain."

    mapped = map_citations(text, built)

    valid = {f"S{i}" for i in range(1, supplied + 1)}
    in_text = set(re.findall(r"\[(S\d+)\]", mapped.text))
    assert in_text <= valid
    assert {f"S{c.marker}" for c in mapped.citations} == in_text
    assert not set(mapped.dropped_markers) & valid
    assert len({c.marker for c in mapped.citations}) == len(mapped.citations)
    for c in mapped.citations:
        assert built.source(f"S{c.marker}") is not None


def test_mapping_never_touches_text_outside_markers() -> None:
    """The model's own words are kept: only markers are rewritten."""
    words = "Payday: 31st; leave = 25 days (full-time) & bonuses in March!"
    mapped = map_citations(f"{words} [S1]", context())
    assert mapped.text == f"{words} [S1]"


def test_messages_are_chat_messages() -> None:
    assert ChatMessage("user", "x").role == "user"


# --- edges found by mutation testing --------------------------------------------------------


def test_a_forged_label_cited_twice_is_reported_once() -> None:
    mapped = map_citations("A [S9]. B [S9][S1].", context())
    assert mapped.dropped_markers == ["S9"]
    assert mapped.text == "A. B [S1]."


def test_removing_a_forged_marker_leaves_no_stray_whitespace() -> None:
    mapped = map_citations("[S9] Twenty-five days [S1].\n", context())
    assert mapped.text == "Twenty-five days [S1]."


def test_a_snippet_exactly_at_the_limit_is_kept_whole() -> None:
    text = "y" * SNIPPET_CHARS
    assert snippet(text) == text


def test_a_snippet_never_ends_in_half_a_word() -> None:
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"]
    text = " ".join(words * 20)
    for limit in range(20, 90):
        cut = snippet(text, limit=limit)
        assert len(cut) <= limit
        assert cut[:-1].split()[-1] in words, (limit, cut)


def test_long_filenames_and_sections_are_capped_visibly() -> None:
    exact = "e" * 251 + ".pdf"  # 255: fits as it is
    [kept] = map_citations("[S1]", context([chunk(5, "t", 0.1, filename=exact)])).citations
    assert kept.document_filename == exact
    long = chunk(6, "t", 0.1, filename="f" * 400 + ".pdf", section="s" * 3000)
    [capped] = map_citations("[S1]", context([long])).citations
    assert capped.document_filename.endswith("…")
    assert capped.section_path is not None
    assert capped.section_path.endswith("…")


class TimedLLM(FakeLLM):
    """Reports a fixed latency (the fake's is always 0)."""

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> Completion:
        done = await super().complete(messages, max_tokens=max_tokens, temperature=temperature)
        return replace(done, latency_ms=812.5)


async def test_the_answer_reports_the_models_latency_and_what_the_budget_left_out() -> None:
    fits_one = ContextBuilder(budget=6000).build([VACATION]).tokens  # room for one block
    llm = TimedLLM(["Twenty-five days [S1]."])

    answer = await AnswerGenerator(llm, ContextBuilder(budget=fits_one)).answer(QUESTION, CHUNKS)

    assert answer.latency_ms == 812.5
    assert answer.sources == 1
    assert answer.omitted == [PAYDAY.chunk_id, BONUS.chunk_id]
