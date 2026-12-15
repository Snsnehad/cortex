"""The answer evaluation runner (TASK-14.04), wired end to end on a tiny corpus.

Real PostgreSQL, Qdrant, ingestion, retrieval, answer prompt and citation mapper; a scripted
model that reads the numbered sources it is given and cites one of them, and a scripted
judge. The numbers prove the plumbing (citations mapped back to corpus places, refusals and
verdicts recorded, the summary built), not answer quality.
"""

import re
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.rag.evaluation.answers import JUDGE_SYSTEM, AnswerOutcome, Verdict, summarise_answers
from app.rag.generation.prompts import NOT_FOUND_ANSWER
from app.rag.index.services import IndexingServices
from app.rag.llm import ChatMessage, FakeLLM, LLMUnavailableError
from app.rag.retrieval.pipeline import RetrievalConfig
from app.rag.retrieval.rerank import NoOpReranker
from app.storage.local import LocalStorage
from scripts import eval_answers
from scripts.eval_answers import Tokens, answer_question
from scripts.eval_retrieval import CorpusFile, Evaluation, index_corpus
from tests.integration.test_eval_retrieval import GUIDE, NOTES, QUESTIONS

pytestmark = pytest.mark.anyio

OWLS, HERONS, FLAMINGOS = QUESTIONS  # gold: guide > Owls; guide > Herons; none

_BLOCK = re.compile(r'<source id="(S\d+)" file="([^"]+)"[^>]*>(.*?)</source>', re.DOTALL)


def label_of(messages: Sequence[ChatMessage], *, file: str, text: str = "") -> str:
    for label, filename, body in _BLOCK.findall(messages[-1].content):
        if filename == file and text in body:
            return str(label)
    raise AssertionError(f"no source from {file} holding {text!r}")


def answer(messages: Sequence[ChatMessage]) -> str:
    """Owls: cites the right section. Herons: cites the notes file (wrong). Else: not found."""
    prompt = messages[-1].content
    if OWLS.question in prompt:
        return f"Owls hunt at night [{label_of(messages, file='guide.md', text='Owls hunt')}]."
    if HERONS.question in prompt:
        return f"They stand still [{label_of(messages, file='notes.txt')}]."
    return NOT_FOUND_ANSWER


def verdict(messages: Sequence[ChatMessage]) -> str:
    assert messages[0].content == JUDGE_SYSTEM
    if messages[-1].content.split("\nAnswer:\n")[-1].startswith("Owls hunt at night"):
        return '{"verdict": "supported", "unsupported_claims": []}'
    return "I think it is mostly fine."  # not JSON: recorded as a judge error


@pytest.fixture
async def evaluation(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    indexing: IndexingServices,
    tmp_path: Path,
) -> Evaluation:
    files = [CorpusFile("guide", "guide.md", GUIDE), CorpusFile("notes", "notes.txt", NOTES)]
    indexed = await index_corpus(
        session_factory, test_settings, indexing, LocalStorage(tmp_path / "files"), files
    )
    return Evaluation(test_settings, session_factory, indexing, NoOpReranker(), indexed)


async def test_answers_are_scored_cited_refused_and_judged(evaluation: Evaluation) -> None:
    llm, judge_llm = FakeLLM(default=answer), FakeLLM(default=verdict)
    tokens = {"answer": Tokens(), "judge": Tokens()}
    config = RetrievalConfig.from_settings(evaluation.settings.rag)

    owls, herons, flamingos = [
        await answer_question(evaluation, llm, judge_llm, q, config, tokens) for q in QUESTIONS
    ]

    assert owls.score.outcome is AnswerOutcome.ANSWERED
    assert (owls.score.citations, owls.score.correct_citations, owls.score.facts_cited) == (1, 1, 1)
    assert owls.cited[0]["document"] == "guide"
    assert owls.cited[0]["section_path"] == "Field guide > Owls"
    assert owls.score.verdict is Verdict.SUPPORTED
    assert owls.answer is not None
    assert owls.answer.startswith("Owls hunt at night [S")
    assert owls.sources > 0
    assert owls.error is None

    assert herons.score.outcome is AnswerOutcome.ANSWERED
    assert (herons.score.citations, herons.score.correct_citations) == (1, 0)
    assert herons.cited[0]["document"] == "notes"
    assert herons.score.verdict is None
    assert herons.error == "judge: the judge did not reply with JSON"

    assert flamingos.score.outcome is AnswerOutcome.NOT_FOUND
    assert flamingos.score.refused
    assert flamingos.answer == NOT_FOUND_ANSWER

    # Three answers asked for; only the two answers were judged.
    assert (tokens["answer"].calls, tokens["judge"].calls) == (3, 2)
    assert tokens["answer"].prompt > 0
    assert len(judge_llm.calls) == 2
    sources = judge_llm.calls[0].messages[-1].content
    assert '<source id="S1"' in sources  # the judge saw the numbered sources

    summary = summarise_answers([owls.score, herons.score, flamingos.score])
    assert summary["citation_precision"] == 0.5
    assert summary["refusal_rate_unanswerable"] == 1
    assert summary["faithfulness"] == {
        "supported": 1,
        "partially_supported": 0,
        "unsupported": 0,
    }


async def test_a_model_failure_is_recorded_not_raised(evaluation: Evaluation) -> None:
    llm = FakeLLM([LLMUnavailableError("down")])
    tokens = {"answer": Tokens(), "judge": Tokens()}
    config = RetrievalConfig.from_settings(evaluation.settings.rag)

    record = await answer_question(evaluation, llm, llm, OWLS, config, tokens)

    assert record.score.outcome is AnswerOutcome.FAILED
    assert record.error == "answer: down"
    assert record.answer is None
    assert tokens["answer"].calls == 0


async def test_without_sources_the_model_is_not_called(evaluation: Evaluation) -> None:
    llm = FakeLLM(default=answer)
    tokens = {"answer": Tokens(), "judge": Tokens()}
    # No chunk scores this high: retrieval returns nothing, the answer is not-found at once.
    config = replace(RetrievalConfig.from_settings(evaluation.settings.rag), min_score=1000.0)

    record = await answer_question(evaluation, llm, llm, OWLS, config, tokens)

    assert record.score.outcome is AnswerOutcome.NOT_FOUND
    assert record.sources == 0
    assert llm.calls == []
    assert tokens["answer"].calls == 0


def test_the_fake_model_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORTEX_LLM__PROVIDER", "fake")

    assert eval_answers.main(["--limit", "1"]) == 2
