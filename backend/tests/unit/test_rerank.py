"""Reranking (TASK-09.02): the real cross-encoder on a crafted case, and its contract.
The model (80 MB) is cached in the repository's model_cache/ (and in CI)."""

import uuid
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.config.settings import RAGSettings
from app.rag.embeddings import EmbeddingRequestError, EmbeddingUnavailableError
from app.rag.retrieval.hydrate import RetrievedChunk
from app.rag.retrieval.rerank import (
    CrossEncoderReranker,
    NoOpReranker,
    Reranker,
    create_reranker,
    cut_to_words,
)

pytestmark = pytest.mark.anyio

MODEL_CACHE = str(Path(__file__).resolve().parents[3] / "model_cache")
MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
QUESTION = "How many vacation days do employees get?"


def chunk(text: str, score: float = 0.5, index: int = 0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        score=score,
        document_id=uuid.uuid4(),
        knowledge_base_id=uuid.uuid4(),
        chunk_index=index,
        text=text,
        token_count=len(text.split()),
        page_start=None,
        page_end=None,
        section_path=None,
        document_filename="handbook.pdf",
    )


def loaded(reranker: CrossEncoderReranker) -> bool:
    return reranker._model is not None


@pytest.fixture(scope="module")
def reranker() -> CrossEncoderReranker:
    return CrossEncoderReranker(MODEL, cache_dir=MODEL_CACHE, threads=2, max_words=200)


# --- the real model -------------------------------------------------------------------------


async def test_the_reranker_puts_the_answer_above_keyword_matches(
    reranker: CrossEncoderReranker,
) -> None:
    """Retrieval order (keyword-heavy first) is corrected: the passage that answers the
    question in other words goes to the top, the unrelated one to the bottom."""
    keyword_stuffed = chunk(
        "Vacation days: the office kitchen is cleaned on vacation days and holidays.", 0.9
    )
    answer = chunk("Full-time staff receive twenty-five days of paid leave per calendar year.", 0.5)
    related = chunk("Employees must book vacation days in the HR portal before travelling.", 0.7)
    unrelated = chunk("The cafeteria serves vegetarian lunches every day.", 0.3)

    ranked = await reranker.rerank(QUESTION, [keyword_stuffed, related, answer, unrelated])

    assert ranked[0].chunk_id == answer.chunk_id
    assert ranked[-1].chunk_id == unrelated.chunk_id
    assert [c.score for c in ranked] == sorted((c.score for c in ranked), reverse=True)
    assert ranked[0].score != answer.score  # the reranker's own score, not retrieval's
    assert {c.chunk_id for c in ranked} == {
        c.chunk_id for c in [keyword_stuffed, related, answer, unrelated]
    }


async def test_the_model_loads_on_first_use_only() -> None:
    fresh = CrossEncoderReranker(MODEL, cache_dir=MODEL_CACHE)
    assert not loaded(fresh)
    assert await fresh.rerank(QUESTION, []) == []
    assert not loaded(fresh)  # nothing to rerank: nothing loaded
    await fresh.rerank(QUESTION, [chunk("Paid leave is 25 days.")])
    assert loaded(fresh)
    await fresh.aclose()
    assert not loaded(fresh)  # released


# --- the contract (with a stand-in model) ---------------------------------------------------


class ScriptedModel:
    """Scores each passage by a value hidden in it ("score=3"); records what it was given."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], int]] = []

    def rerank(self, question: str, passages: list[str], batch_size: int) -> list[float]:
        self.calls.append((question, passages, batch_size))
        return [float(p.split("score=")[1].split()[0]) for p in passages]


def scripted(max_words: int = 200) -> tuple[CrossEncoderReranker, ScriptedModel]:
    model = ScriptedModel()
    reranker = CrossEncoderReranker(MODEL, cache_dir=MODEL_CACHE, max_words=max_words)
    reranker._model = model  # type: ignore[assignment]
    return reranker, model


async def test_order_follows_the_scores_and_ties_keep_the_previous_order() -> None:
    reranker, _ = scripted()
    a, b, c, d = (chunk(f"passage score={s}", index=i) for i, s in enumerate([1, 5, 5, 2]))

    ranked = await reranker.rerank("q", [a, b, c, d])

    assert [x.chunk_index for x in ranked] == [1, 2, 3, 0]  # b and c tie: b stays first
    assert [x.score for x in ranked] == [5.0, 5.0, 2.0, 1.0]


async def test_passages_are_cut_before_scoring_and_sent_in_small_batches() -> None:
    reranker, model = scripted(max_words=5)
    long_text = "score=7 " + " ".join(f"word{i}" for i in range(50))

    [ranked] = await reranker.rerank("  the question ", [chunk(long_text)])

    question, passages, batch = model.calls[0]
    assert passages == ["score=7 word0 word1 word2 word3"]  # 5 words
    assert question == "  the question "
    assert batch == 4
    assert ranked.text == long_text  # the chunk itself keeps its full text


async def test_a_wrong_number_of_scores_is_refused() -> None:
    reranker, model = scripted()
    model.rerank = lambda question, passages, batch_size: [1.0]  # type: ignore[method-assign]
    with pytest.raises(EmbeddingRequestError, match="1 scores for 2 passages"):
        await reranker.rerank("q", [chunk("a score=1"), chunk("b score=2")])


def test_cutting_to_words() -> None:
    assert cut_to_words("one two three", 5) == "one two three"
    assert cut_to_words("one two three", 2) == "one two"
    assert cut_to_words("  spaced   words  ", 1) == "spaced"


async def test_the_no_op_reranker_changes_nothing() -> None:
    chunks = [chunk("a", 0.2), chunk("b", 0.9)]
    assert await NoOpReranker().rerank("q", chunks) == chunks
    assert isinstance(NoOpReranker(), Reranker)


# --- loading failures and settings ----------------------------------------------------------


async def test_an_unknown_model_is_a_request_error() -> None:
    with pytest.raises(EmbeddingRequestError, match="not available"):
        await CrossEncoderReranker("nobody/no-such-reranker", cache_dir=MODEL_CACHE).rerank(
            "q", [chunk("x")]
        )


async def test_a_failed_download_is_temporary(monkeypatch: pytest.MonkeyPatch) -> None:
    import fastembed.rerank.cross_encoder as module

    def offline(*args: Any, **kwargs: Any) -> None:
        raise OSError("network unreachable")

    monkeypatch.setattr(module, "TextCrossEncoder", offline)
    with pytest.raises(EmbeddingUnavailableError):
        await CrossEncoderReranker(MODEL, cache_dir=MODEL_CACHE).rerank("q", [chunk("x")])


def test_the_onnx_session_is_built_lean(monkeypatch: pytest.MonkeyPatch) -> None:
    """Threads from the settings, and the ONNX memory arena off (with it, peaks were far
    higher in the measurements behind the defaults)."""
    import fastembed.rerank.cross_encoder as module

    seen: dict[str, Any] = {}

    class Recording:
        def __init__(self, name: str, **kwargs: Any) -> None:
            seen.update(kwargs, name=name)

    monkeypatch.setattr(module, "TextCrossEncoder", Recording)
    CrossEncoderReranker(MODEL, cache_dir="somewhere", threads=3)._load()
    assert seen == {
        "name": MODEL,
        "cache_dir": "somewhere",
        "threads": 3,
        "enable_cpu_mem_arena": False,
    }


def test_settings_reach_the_reranker() -> None:
    settings = Settings(
        _env_file=None,
        rag=RAGSettings(reranker_model=MODEL, rerank_threads=3, rerank_max_words=50),
    )
    built = create_reranker(settings)
    assert isinstance(built, CrossEncoderReranker)
    assert (built._model_name, built._threads, built._max_words, built._model) == (
        MODEL,
        3,
        50,
        None,
    )


def test_reranking_is_off_by_default() -> None:
    rag = RAGSettings()
    assert (rag.rerank_enabled, rag.rerank_top_n, rag.rerank_max_words, rag.rerank_threads) == (
        False,
        10,
        200,
        2,
    )
