"""The retrieval pipeline (TASK-09.03): every configuration path, with stand-in retrievers,
hydration and reranker so ranks and scores are exact. The real stages have their own tests;
the API tests run the whole pipeline against Qdrant and PostgreSQL."""

import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest
from prometheus_client import REGISTRY

from app.config.settings import RAGSettings
from app.core.errors import ValidationFailedError
from app.rag.index.vector_index import Hit
from app.rag.retrieval import pipeline as module
from app.rag.retrieval.dense import DenseResult
from app.rag.retrieval.hydrate import Hydrated, RetrievedChunk
from app.rag.retrieval.pipeline import (
    Provenance,
    RerankDisabledError,
    RetrievalConfig,
    RetrievalPipeline,
)
from app.rag.retrieval.sparse import SparseResult
from app.rag.retrieval.trace import RetrievalTrace

pytestmark = pytest.mark.anyio

IDS = {name: uuid.UUID(int=i + 1) for i, name in enumerate("ABCDEFGH")}
NAMES = {value: key for key, value in IDS.items()}


def hit(name: str, score: float) -> Hit:
    return Hit(
        id=IDS[name],
        score=score,
        document_id=uuid.UUID(int=100),
        knowledge_base_id=uuid.UUID(int=200),
        chunk_index=0,
    )


def config(**changes: Any) -> RetrievalConfig:
    base = RetrievalConfig(
        mode="hybrid",
        top_k_dense=40,
        top_k_sparse=40,
        fused_k=30,
        rerank=False,
        rerank_top_n=10,
        final_k=6,
        min_score=None,
        dense_weight=1.0,
        sparse_weight=1.0,
        rrf_k=60,
        rerank_allowed=True,
    )
    return replace(base, **changes)


class World:
    """What the stand-ins return, and what they were asked."""

    def __init__(self) -> None:
        self.dense: list[Hit] = []
        self.sparse: list[Hit] = []
        self.gone: set[str] = set()  # chunks hydration refuses
        self.rerank_scores: dict[str, float] = {}
        self.calls: dict[str, Any] = {}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = World()

    class Dense:
        def __init__(self, embedder: Any, index: Any) -> None: ...

        async def retrieve(self, scope: Any, query: str, *, top_k: int) -> DenseResult:
            w.calls["dense"] = (query, top_k)
            return DenseResult(hits=list(w.dense), embed_ms=1.04, search_ms=2.06)

    class Sparse:
        def __init__(self, encoder: Any, index: Any, session: Any) -> None: ...

        async def retrieve(self, scope: Any, query: str, *, top_k: int) -> SparseResult:
            w.calls["sparse"] = (query, top_k)
            return SparseResult(
                hits=list(w.sparse), encode_ms=3.0, weigh_ms=4.0, search_ms=5.0, terms=1
            )

    async def hydrate(session: Any, scope: Any, hits: Sequence[Hit]) -> Hydrated:
        w.calls["hydrate"] = [NAMES[h.id] for h in hits]
        kept = [h for h in hits if NAMES[h.id] not in w.gone]
        chunks = [
            RetrievedChunk(
                chunk_id=h.id,
                score=h.score,
                document_id=h.document_id,
                knowledge_base_id=h.knowledge_base_id,
                chunk_index=h.chunk_index,
                text=f"text of {NAMES[h.id]}",
                token_count=3,
                page_start=None,
                page_end=None,
                section_path=None,
                document_filename=f"{NAMES[h.id]}.pdf",
            )
            for h in kept
        ]
        return Hydrated(chunks=chunks, dropped=len(hits) - len(kept))

    monkeypatch.setattr(module, "DenseRetriever", Dense)
    monkeypatch.setattr(module, "SparseRetriever", Sparse)
    monkeypatch.setattr(module, "hydrate", hydrate)
    return w


class ScriptedReranker:
    def __init__(self, world: World) -> None:
        self.world = world

    async def rerank(self, question: str, chunks: Sequence[RetrievedChunk]) -> list[RetrievedChunk]:
        self.world.calls["rerank"] = (question, [NAMES[c.chunk_id] for c in chunks])
        scored = [replace(c, score=self.world.rerank_scores[NAMES[c.chunk_id]]) for c in chunks]
        return sorted(scored, key=lambda c: -c.score)

    async def aclose(self) -> None:
        return None


async def run(world: World, cfg: RetrievalConfig, query: str = "the question") -> Any:
    pipeline = RetrievalPipeline(
        embedder=None,  # type: ignore[arg-type]
        sparse_encoder=None,  # type: ignore[arg-type]
        index=None,  # type: ignore[arg-type]
        reranker=ScriptedReranker(world),
        session=None,  # type: ignore[arg-type]
    )
    return await pipeline.run(None, query, cfg)  # type: ignore[arg-type]


def names(result: Any) -> list[str]:
    return [NAMES[c.chunk_id] for c in result.chunks]


def expected(**fields: Any) -> Provenance:
    return Provenance(**fields)  # takes pytest.approx for the scores


def prov(result: Any, name: str) -> Provenance:
    provenance: Provenance = result.provenance[IDS[name]]
    return provenance


# --- hybrid ---------------------------------------------------------------------------------


async def test_hybrid_fuses_both_lists_and_says_how_each_hit_got_there(world: World) -> None:
    world.dense = [hit("A", 0.9), hit("B", 0.8), hit("C", 0.7)]
    world.sparse = [hit("C", 12.0), hit("D", 9.0)]

    result = await run(world, config(top_k_dense=7, top_k_sparse=9))

    assert world.calls["dense"] == ("the question", 7)
    assert world.calls["sparse"] == ("the question", 9)
    assert names(result)[0] == "C"  # in both lists
    assert set(names(result)) == {"A", "B", "C", "D"}
    assert prov(result, "C") == expected(
        dense_rank=3, sparse_rank=1, fused_score=pytest.approx(1 / 63 + 1 / 61)
    )
    assert prov(result, "A") == expected(dense_rank=1, fused_score=pytest.approx(1 / 61))
    assert prov(result, "D") == expected(sparse_rank=2, fused_score=pytest.approx(1 / 62))
    assert [c.score for c in result.chunks] == [
        prov(result, n).fused_score for n in names(result)
    ]  # the final score is the fused one
    assert result.trace.counts["candidates"] == 4
    assert result.trace.stages_ms == {
        "dense_embed": 1.0,
        "dense_search": 2.1,
        "sparse_encode": 3.0,
        "sparse_weigh": 4.0,
        "sparse_search": 5.0,
        "fuse": result.trace.stages_ms["fuse"],
        "hydrate": result.trace.stages_ms["hydrate"],
    }


@pytest.mark.parametrize(
    ("dense_weight", "sparse_weight", "first"), [(3.0, 1.0, "A"), (1.0, 3.0, "B")]
)
async def test_the_weights_decide_between_the_retrievers(
    world: World, dense_weight: float, sparse_weight: float, first: str
) -> None:
    world.dense = [hit("A", 0.9), hit("B", 0.8)]
    world.sparse = [hit("B", 5.0), hit("A", 4.0)]

    result = await run(world, config(dense_weight=dense_weight, sparse_weight=sparse_weight))

    assert names(result)[0] == first


async def test_a_weight_of_zero_skips_that_retriever(world: World) -> None:
    world.dense = [hit("A", 0.9)]
    world.sparse = [hit("B", 5.0)]

    keywords_only = await run(world, config(dense_weight=0.0))
    assert "dense" not in world.calls
    assert names(keywords_only) == ["B"]
    assert "dense_embed" not in keywords_only.trace.stages_ms

    world.calls.clear()
    meaning_only = await run(world, config(sparse_weight=0.0))
    assert "sparse" not in world.calls
    assert names(meaning_only) == ["A"]
    assert "sparse_encode" not in meaning_only.trace.stages_ms


async def test_fused_k_limits_what_is_hydrated(world: World) -> None:
    world.dense = [hit(n, 1.0 - i / 10) for i, n in enumerate("ABCDE")]

    result = await run(world, config(fused_k=3, final_k=3))

    assert world.calls["hydrate"] == ["A", "B", "C"]
    assert result.trace.counts["candidates"] == 3


# --- a single retriever ---------------------------------------------------------------------


async def test_dense_mode_keeps_the_retrievers_order_and_scores(world: World) -> None:
    world.dense = [hit("B", 0.8), hit("A", 0.6)]
    world.sparse = [hit("C", 9.0)]

    result = await run(world, config(mode="dense", sparse_weight=0.0, top_k_dense=5))

    assert "sparse" not in world.calls
    assert world.calls["dense"] == ("the question", 5)
    assert names(result) == ["B", "A"]
    assert [c.score for c in result.chunks] == [0.8, 0.6]
    assert prov(result, "A") == expected(dense_rank=2)
    assert "sparse_search" not in result.trace.stages_ms


async def test_sparse_mode_ignores_the_weights(world: World) -> None:
    world.dense = [hit("A", 0.9)]
    world.sparse = [hit("C", 9.0), hit("D", 7.0)]

    result = await run(world, config(mode="sparse", sparse_weight=0.0, top_k_sparse=3))

    assert "dense" not in world.calls
    assert world.calls["sparse"] == ("the question", 3)
    assert names(result) == ["C", "D"]
    assert [c.score for c in result.chunks] == [9.0, 7.0]
    assert prov(result, "D") == expected(sparse_rank=2)
    assert result.trace.counts["candidates"] == 2


# --- reranking ------------------------------------------------------------------------------


async def test_reranking_reorders_only_the_best_candidates(world: World) -> None:
    world.dense = [hit(n, 1.0 - i / 10) for i, n in enumerate("ABCDE")]
    world.rerank_scores = {"A": -2.0, "B": 1.5, "C": 4.0}

    result = await run(
        world, config(mode="dense", rerank=True, rerank_top_n=3, final_k=3), query="  q  "
    )

    assert world.calls["rerank"] == ("q", ["A", "B", "C"])  # the trimmed question
    assert names(result) == ["C", "B", "A"]  # D and E were never reranked: left out
    assert [c.score for c in result.chunks] == [4.0, 1.5, -2.0]
    assert prov(result, "C") == expected(dense_rank=3, rerank_score=4.0)
    assert "rerank" in result.trace.stages_ms


async def test_after_fusion_the_reranker_keeps_the_fused_provenance(world: World) -> None:
    world.dense = [hit("A", 0.9)]
    world.sparse = [hit("A", 5.0), hit("B", 4.0)]
    world.rerank_scores = {"A": 0.1, "B": 2.0}

    result = await run(world, config(rerank=True, rerank_top_n=2, final_k=2))

    assert names(result) == ["B", "A"]
    assert prov(result, "A") == expected(
        dense_rank=1,
        sparse_rank=1,
        fused_score=pytest.approx(2 / 61),
        rerank_score=0.1,
    )


async def test_without_reranking_the_reranker_is_never_called(world: World) -> None:
    world.dense = [hit("A", 0.9)]
    result = await run(world, config(mode="dense", rerank=False))
    assert "rerank" not in world.calls
    assert "rerank" not in result.trace.stages_ms


async def test_nothing_left_after_hydration_means_nothing_to_rerank(world: World) -> None:
    world.dense = [hit("A", 0.9)]
    world.gone = {"A"}
    result = await run(world, config(mode="dense", rerank=True))
    assert "rerank" not in world.calls
    assert (result.chunks, result.trace.counts["dropped"]) == ([], 1)


# --- min_score, final_k, dropped ------------------------------------------------------------


async def test_min_score_applies_to_the_final_score(world: World) -> None:
    world.dense = [hit("A", 0.9), hit("B", 0.5), hit("C", 0.49)]

    result = await run(world, config(mode="dense", min_score=0.5))

    assert names(result) == ["A", "B"]  # 0.5 itself is kept


async def test_min_score_after_reranking_uses_the_reranker_score(world: World) -> None:
    world.dense = [hit("A", 0.9), hit("B", 0.1)]
    world.rerank_scores = {"A": -1.0, "B": 3.0}

    result = await run(
        world, config(mode="dense", rerank=True, rerank_top_n=2, final_k=2, min_score=0.0)
    )

    assert names(result) == ["B"]


async def test_final_k_and_dropped(world: World) -> None:
    world.dense = [hit(n, 1.0 - i / 10) for i, n in enumerate("ABCDEF")]
    world.gone = {"B"}

    result = await run(world, config(mode="dense", final_k=3))

    assert names(result) == ["A", "C", "D"]
    assert (result.trace.counts["dropped"], result.trace.counts["candidates"]) == (
        1,
        6,
    )  # candidates: before hydration
    assert set(result.provenance) == {IDS[n] for n in "ACD"}


# --- the configuration ----------------------------------------------------------------------


def test_defaults_come_from_the_settings() -> None:
    rag = RAGSettings(
        top_k_dense=11,
        top_k_sparse=12,
        fused_k=13,
        rerank_enabled=True,
        rerank_top_n=9,
        final_k=4,
        min_score=0.25,
        dense_weight=2.0,
        sparse_weight=0.5,
        rrf_k=30,
    )
    assert RetrievalConfig.from_settings(rag) == RetrievalConfig(
        mode="hybrid",
        top_k_dense=11,
        top_k_sparse=12,
        fused_k=13,
        rerank=True,
        rerank_top_n=9,
        final_k=4,
        min_score=0.25,
        dense_weight=2.0,
        sparse_weight=0.5,
        rrf_k=30,
        rerank_allowed=True,
    )
    assert RetrievalConfig.from_settings(RAGSettings()).rerank_allowed is False


def test_overrides_replace_only_what_is_given() -> None:
    base = config(rerank_allowed=False)
    changed = base.with_overrides(mode="sparse", final_k=None, top_k_sparse=5, min_score=None)
    assert changed == replace(base, mode="sparse", top_k_sparse=5)


def test_reranking_can_be_switched_on_only_where_the_server_allows_it() -> None:
    with pytest.raises(RerankDisabledError) as caught:
        config(rerank_allowed=False).with_overrides(rerank=True)
    assert caught.value.code == "RERANK_DISABLED"
    assert config(rerank_allowed=False).with_overrides(rerank=False).rerank is False
    assert config(rerank_allowed=True).with_overrides(rerank=True).rerank is True
    on_by_default = config(rerank=True, rerank_allowed=True)
    assert on_by_default.with_overrides(rerank=False).rerank is False  # always may switch off


async def test_the_pipeline_checks_its_configuration_itself(world: World) -> None:
    with pytest.raises(RerankDisabledError):
        await run(world, config(rerank=True, rerank_allowed=False))
    assert world.calls == {}  # refused before any retrieval


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"final_k": 31}, "final_k cannot exceed fused_k"),
        ({"rerank": True, "rerank_top_n": 5, "final_k": 6}, "final_k cannot exceed rerank_top_n"),
        ({"dense_weight": 0.0, "sparse_weight": 0.0}, "needs a weight above 0"),
        ({"dense_weight": -1.0}, "must not be negative"),
        ({"final_k": 0}, "final_k must be between"),
        ({"final_k": 51, "fused_k": 60}, "final_k must be between"),
        ({"top_k_dense": 0}, "top_k_dense is out of range"),
        ({"top_k_sparse": 201}, "top_k_sparse is out of range"),
        ({"fused_k": 201}, "fused_k is out of range"),
        ({"rerank_top_n": 0}, "rerank_top_n is out of range"),
        ({"rrf_k": 0}, "rrf_k is out of range"),
    ],
)
def test_configurations_that_do_not_fit_together_are_refused(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationFailedError, match=message):
        config(**changes).check()


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "dense", "final_k": 40, "fused_k": 30},  # fused_k is hybrid's
        {"mode": "sparse", "dense_weight": 0.0, "sparse_weight": 0.0},  # weights are hybrid's
        {"rerank": True, "rerank_top_n": 6, "final_k": 6},
        {"rrf_k": 10_000, "top_k_dense": 200, "final_k": 50, "fused_k": 50},
    ],
)
def test_configurations_at_the_limits_are_accepted(changes: dict[str, Any]) -> None:
    config(**changes).check()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"rerank_top_n": 31}, "rerank_top_n cannot exceed rag.fused_k"),
        ({"rerank_enabled": True, "rerank_top_n": 5, "final_k": 6}, "final_k cannot exceed"),
    ],
)
def test_settings_that_do_not_fit_together_are_refused_at_startup(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        RAGSettings(**changes)


def test_settings_at_the_limits_are_accepted() -> None:
    RAGSettings(rerank_top_n=30)  # = fused_k
    RAGSettings(rerank_enabled=True, rerank_top_n=6, final_k=6)
    RAGSettings(rerank_enabled=False, rerank_top_n=5, final_k=6)  # only checked when reranking


# --- the trace (TASK-09.04) -----------------------------------------------------------------


def searches(mode: str, outcome: str) -> float:
    labels = {"mode": mode, "outcome": outcome}
    return REGISTRY.get_sample_value("cortex_retrieval_searches_total", labels) or 0.0


async def test_the_trace_counts_what_each_stage_kept(world: World) -> None:
    world.dense = [hit(n, 1.0 - i / 10) for i, n in enumerate("ABCD")]
    world.sparse = [hit("A", 5.0), hit("E", 4.0)]
    world.gone = {"B"}
    world.rerank_scores = {"A": 3.0, "C": 0.5, "D": -1.0, "E": 2.0}

    result = await run(world, config(rerank=True, rerank_top_n=10, final_k=2, min_score=0.0))

    assert result.trace.counts == {
        "dense_hits": 4,
        "sparse_hits": 2,
        "candidates": 5,
        "hydrated": 4,
        "dropped": 1,
        "reranked": 4,  # all that was left, below rerank_top_n (10)
        "below_min_score": 1,  # D
        "returned": 2,
    }
    assert list(result.trace.stages_ms) == [
        "dense_embed",
        "dense_search",
        "sparse_encode",
        "sparse_weigh",
        "sparse_search",
        "fuse",
        "hydrate",
        "rerank",
    ]


async def test_a_single_retriever_counts_only_its_own_hits(world: World) -> None:
    world.sparse = [hit("A", 5.0)]
    result = await run(world, config(mode="sparse"))
    assert result.trace.counts == {
        "sparse_hits": 1,
        "candidates": 1,
        "hydrated": 1,
        "dropped": 0,
        "returned": 1,
    }


async def test_the_callers_trace_is_completed_and_recorded(world: World) -> None:
    world.dense = [hit("A", 0.9)]
    trace = RetrievalTrace()
    trace.add("scope", 4.0)
    before = searches("dense", "hits")

    result = await RetrievalPipeline(
        embedder=None,  # type: ignore[arg-type]
        sparse_encoder=None,  # type: ignore[arg-type]
        index=None,  # type: ignore[arg-type]
        reranker=ScriptedReranker(world),
        session=None,  # type: ignore[arg-type]
    ).run(None, "q", config(mode="dense"), trace)  # type: ignore[arg-type]

    assert result.trace is trace
    assert next(iter(trace.stages_ms)) == "scope"
    assert (trace.outcome, trace.total_ms is not None) == ("hits", True)
    assert searches("dense", "hits") == before + 1


async def test_a_search_with_nothing_left_is_recorded_as_no_hits(world: World) -> None:
    before = searches("sparse", "no_hits")
    result = await run(world, config(mode="sparse"))
    assert (result.chunks, result.trace.outcome) == ([], "no_hits")
    assert searches("sparse", "no_hits") == before + 1


async def test_a_failed_search_is_recorded_as_an_error(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(session: Any, scope: Any, hits: Sequence[Hit]) -> Hydrated:
        raise RuntimeError("database gone")

    monkeypatch.setattr(module, "hydrate", broken)
    world.dense = [hit("A", 0.9)]
    trace = RetrievalTrace()
    before = searches("dense", "error")

    with pytest.raises(RuntimeError):
        await RetrievalPipeline(
            embedder=None,  # type: ignore[arg-type]
            sparse_encoder=None,  # type: ignore[arg-type]
            index=None,  # type: ignore[arg-type]
            reranker=ScriptedReranker(world),
            session=None,  # type: ignore[arg-type]
        ).run(None, "q", config(mode="dense"), trace)  # type: ignore[arg-type]

    assert trace.outcome == "error"
    assert "hydrate" in trace.stages_ms  # the time spent before failing
    assert searches("dense", "error") == before + 1


async def test_a_refused_configuration_is_recorded_as_an_error(world: World) -> None:
    before = searches("hybrid", "error")
    with pytest.raises(RerankDisabledError):
        await run(world, config(rerank=True, rerank_allowed=False))
    assert searches("hybrid", "error") == before + 1
