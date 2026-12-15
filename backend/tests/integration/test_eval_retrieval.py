"""The retrieval evaluation runner (TASK-14.03), wired end to end on a tiny corpus.

Real PostgreSQL, Qdrant, ingestion and retrieval pipeline; the deterministic fake embedder
and BM25 stand-in of the ``indexing`` fixture, and no reranker model. The numbers here prove
the plumbing (documents mapped back to corpus ids, pages and sections compared, every mode
run, the report built), not retrieval quality.
"""

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.rag.evaluation.questions import EvalQuestion
from app.rag.index.services import IndexingServices
from app.rag.retrieval.pipeline import RetrievalConfig
from app.rag.retrieval.rerank import NoOpReranker
from app.storage.local import LocalStorage
from scripts.eval_retrieval import (
    MODES,
    CorpusFile,
    config_for,
    evaluate_mode,
    index_corpus,
    report,
    retriever,
    tables,
)

pytestmark = pytest.mark.anyio

GUIDE = b"""# Field guide

## Owls

Owls hunt at night and swallow their prey whole.

## Herons

Herons stand still in shallow water before striking at fish.
"""
# A plain-text distractor: no headings, so no section a gold label could name.
NOTES = b"""Kettles boil water.

Toasters brown bread on both sides at once.
"""


def ask(
    id_: str, text: str, gold: list[dict[str, Any]], evidence: list[dict[str, Any]]
) -> EvalQuestion:
    return EvalQuestion.model_validate(
        {
            "id": id_,
            "type": "factual",
            "question": text,
            "answer": "Yes.",
            "gold": gold,
            "evidence": evidence,
        }
    )


QUESTIONS = [
    ask(
        "q01",
        "When do owls hunt?",
        [{"document": "guide", "section": ["Owls"]}],
        [{"document": "guide", "section": ["Owls"], "text": "Owls hunt at night"}],
    ),
    ask(
        "q02",
        "What do herons do before striking?",
        [{"document": "guide", "section": ["Herons"]}],
        [{"document": "guide", "section": ["Herons"], "text": "Herons stand still"}],
    ),
    EvalQuestion.model_validate(
        {
            "id": "q03",
            "type": "unanswerable",
            "question": "What colour are flamingos?",
            "answer": None,
            "gold": [],
            "evidence": [],
            "note": "Not in the tiny corpus.",
        }
    ),
]


@pytest.fixture
def files() -> list[CorpusFile]:
    return [CorpusFile("guide", "guide.md", GUIDE), CorpusFile("notes", "notes.txt", NOTES)]


async def test_the_corpus_is_indexed_and_every_mode_is_scored(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    indexing: IndexingServices,
    files: list[CorpusFile],
    tmp_path: Path,
) -> None:
    indexed = await index_corpus(
        session_factory, test_settings, indexing, LocalStorage(tmp_path / "files"), files
    )

    assert sorted(indexed.documents.values()) == ["guide", "notes"]
    assert len(indexed.scope.knowledge_base_ids) == 1
    retrieve = retriever(session_factory, indexing, NoOpReranker(), indexed)
    base = RetrievalConfig.from_settings(test_settings.rag)
    # Each chunk comes back under its own corpus id, with its section or (none) pages.
    located, _ = await retrieve("toasters bread", config_for(base, MODES[0]))  # dense: all
    by_document = {chunk.document: chunk for chunk in located}
    assert set(by_document) == {"guide", "notes"}
    assert by_document["notes"].section_path is None
    assert {c.section_path for c in located if c.document == "guide"} >= {
        "Field guide > Owls",
        "Field guide > Herons",
    }
    reports = []
    for mode in MODES:
        result = await evaluate_mode(retrieve, mode, config_for(base, mode), QUESTIONS)
        assert len(result.scores) == 2  # the unanswerable question is not scored
        assert len(result.latency_ms) == 3  # but it is timed
        assert len(result.top_score["unanswerable"]) == 1
        reports.append(report(result))

    by_mode = {r["mode"]: r for r in reports}
    assert set(by_mode) == {m.name for m in MODES}
    for r in reports:
        assert 0 <= r["recall"][5] <= r["recall"][10] <= 1
        assert 0 <= r["mrr"] <= 1
        assert r["latency_ms"]["p50"] <= r["latency_ms"]["p95"] <= r["latency_ms"]["p99"]
        assert set(r["by_type"]) == {"factual"}
    # Only three sections and a text block exist: 10 results hold everything, so every gold
    # section is found by every mode (the fake models rank, but cannot miss here).
    assert all(r["recall"][10] == 1 for r in reports)
    assert "| dense |" in tables(reports)


def test_modes_ask_for_ten_results_and_rerank_only_where_named(test_settings: Settings) -> None:
    base = RetrievalConfig.from_settings(test_settings.rag)

    configs = {mode.name: config_for(base, mode) for mode in MODES}

    assert {c.final_k for c in configs.values()} == {10}
    assert all(c.min_score is None for c in configs.values())
    assert [name for name, c in configs.items() if c.rerank] == [
        "hybrid+rerank",
        "hybrid+rerank30",
    ]
    assert configs["hybrid+rerank"].rerank_top_n == 10
    assert configs["hybrid+rerank30"].rerank_top_n == 30
    assert (configs["dense"].mode, configs["sparse"].mode) == ("dense", "sparse")
