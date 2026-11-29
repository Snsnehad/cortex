"""Weighted reciprocal rank fusion (TASK-09.01): hand-computed rankings and properties."""

import random
import uuid

import pytest

from app.rag.index.vector_index import Hit
from app.rag.retrieval.fusion import FusedHit, reciprocal_rank_fusion

DOC, KB = uuid.uuid4(), uuid.uuid4()
IDS = {name: uuid.UUID(int=i + 1) for i, name in enumerate("abcdefghijklmnopqrstuvwxyz")}


def hits(*names: str, start: float = 0.9) -> list[Hit]:
    """Hits in rank order, with descending original scores."""
    return [
        Hit(
            id=IDS[name],
            score=round(start - i * 0.1, 3),
            document_id=DOC,
            knowledge_base_id=KB,
            chunk_index=i,
            payload={"name": name},
        )
        for i, name in enumerate(names)
    ]


def names(fused: list[FusedHit]) -> list[str]:
    return [f.hit.payload["name"] for f in fused]


def fuse(
    dense: list[Hit],
    sparse: list[Hit],
    *,
    wd: float = 1.0,
    ws: float = 1.0,
    k: int = 60,
    limit: int = 10,
) -> list[FusedHit]:
    return reciprocal_rank_fusion({"dense": (dense, wd), "sparse": (sparse, ws)}, k=k, limit=limit)


# --- hand-computed rankings -----------------------------------------------------------------


def test_equal_weights_by_hand() -> None:
    """dense [a, b, c], sparse [c, a, d], k = 60:
    a = 1/61 + 1/62 = 0.032522, c = 1/63 + 1/61 = 0.032266, b = 1/62, d = 1/63."""
    fused = fuse(hits("a", "b", "c"), hits("c", "a", "d"))

    assert names(fused) == ["a", "c", "b", "d"]
    assert [f.score for f in fused] == pytest.approx(
        [1 / 61 + 1 / 62, 1 / 63 + 1 / 61, 1 / 62, 1 / 63]
    )
    a = fused[0]
    assert a.ranks == {"dense": 1, "sparse": 2}
    assert a.scores == {"dense": 0.9, "sparse": 0.8}
    assert a.as_hit().score == pytest.approx(1 / 61 + 1 / 62)
    assert a.as_hit().id == IDS["a"]
    assert a.hit.chunk_index == 0  # the first hit seen (dense's), not sparse's


def test_a_heavier_list_wins_by_hand() -> None:
    """Same lists, sparse weight 3, k = 1:
    a = 1/2 + 3/3 = 1.5, c = 1/4 + 3/2 = 1.75, b = 1/3, d = 3/4 = 0.75."""
    fused = fuse(hits("a", "b", "c"), hits("c", "a", "d"), ws=3.0, k=1)

    assert names(fused) == ["c", "a", "d", "b"]
    assert [f.score for f in fused] == pytest.approx([1.75, 1.5, 0.75, 1 / 3])


def test_k_flattens_the_advantage_of_the_top() -> None:
    """Small k: a single top-1 beats two middling ranks; large k: being in both wins.
    x only in dense, at rank 1; y at rank 4 in both lists."""
    lists = (hits("x", "p", "s", "y"), hits("q", "r", "t", "y"))
    small = fuse(*lists, k=1)  # x = 1/2 = 0.5; y = 2/5 = 0.4
    large = fuse(*lists, k=60)  # x = 1/61 = 0.0164; y = 2/64 = 0.0313

    small_scores = dict(zip(names(small), (f.score for f in small), strict=True))
    assert small_scores["x"] == pytest.approx(0.5)
    assert small_scores["y"] == pytest.approx(0.4)
    assert names(small).index("x") < names(small).index("y")
    assert names(large)[0] == "y"


def test_a_list_with_weight_zero_is_ignored() -> None:
    fused = fuse(hits("a", "b"), hits("z", "a"), ws=0.0)  # z is only in the ignored list
    assert names(fused) == ["a", "b"]
    assert fused[0].ranks == {"dense": 1}


# --- duplicates and ties --------------------------------------------------------------------


def test_a_chunk_appears_once_and_a_duplicate_within_a_list_does_not_take_a_rank() -> None:
    dense = hits("a", "a", "b")  # a listed twice
    fused = fuse(dense, [])

    assert names(fused) == ["a", "b"]
    assert fused[1].ranks == {"dense": 2}  # b moves up: the duplicate is dropped
    assert fused[0].scores == {"dense": 0.9}  # the first (best) occurrence


def test_a_complete_tie_is_broken_by_chunk_id() -> None:
    """a only in sparse at 1, b only in dense at 1: same score, same best rank, one list
    each. The chunk id decides (a's id is the smaller), whatever the input order."""
    assert names(fuse(hits("b"), hits("a"))) == ["a", "b"]
    assert names(fuse(hits("a"), hits("b"))) == ["a", "b"]


def test_equal_scores_prefer_the_better_best_rank() -> None:
    """d at rank 1 of a list with weight 2 and k = 2: 2/3. e at rank 1 in two lists with
    weight 1 and rank 1: 1/3 + 1/3 = 2/3 as well. Same best rank (1); e is in more lists."""
    fused = reciprocal_rank_fusion(
        {"heavy": (hits("d"), 2.0), "l1": (hits("e"), 1.0), "l2": (hits("e"), 1.0)},
        k=2,
        limit=5,
    )
    assert fused[0].score == pytest.approx(fused[1].score)
    assert names(fused) == ["e", "d"]  # more lists found it


def test_equal_scores_with_different_best_ranks() -> None:
    """With k = 1: y at rank 1 of a weight-1 list = 1/2; c at rank 3 of a weight-2 list
    = 2/4 = 1/2. Same score, one list each; y reached rank 1, c only rank 3. The ids point
    the other way (c < y), so only the best-rank rule puts y first."""
    fused = reciprocal_rank_fusion(
        {"one": (hits("y"), 1.0), "two": (hits("p", "q", "c"), 2.0)}, k=1, limit=10
    )
    by_name = dict(zip(names(fused), fused, strict=True))
    assert by_name["y"].score == pytest.approx(by_name["c"].score)
    assert names(fused).index("y") < names(fused).index("c")


# --- limits and validation ------------------------------------------------------------------


def test_limit_keeps_the_best() -> None:
    fused = fuse(hits("a", "b", "c"), hits("c", "a", "d"), limit=2)
    assert names(fused) == ["a", "c"]


def test_empty_input_gives_nothing() -> None:
    assert fuse([], []) == []
    assert reciprocal_rank_fusion({}, k=60, limit=5) == []


@pytest.mark.parametrize(
    ("k", "limit", "weight", "message"),
    [(0, 5, 1.0, "k must"), (60, 0, 1.0, "limit must"), (60, 5, -0.5, "must not be negative")],
)
def test_invalid_parameters_are_refused(k: int, limit: int, weight: float, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        reciprocal_rank_fusion({"dense": (hits("a"), weight)}, k=k, limit=limit)


# --- properties on random lists -------------------------------------------------------------


@pytest.mark.parametrize("seed", range(200))
def test_fusion_properties(seed: int) -> None:
    rng = random.Random(seed)
    pool = list("abcdefgh")
    lists = {
        name: (hits(*rng.sample(pool, rng.randint(0, len(pool)))), rng.choice([0.0, 0.5, 1.0, 2.0]))
        for name in ("dense", "sparse", "third")[: rng.randint(1, 3)]
    }
    k, limit = rng.randint(1, 100), rng.randint(1, 10)

    fused = reciprocal_rank_fusion(lists, k=k, limit=limit)

    counted = {h.id for hs, w in lists.values() if w > 0 for h in hs}
    assert len(fused) == min(limit, len(counted))
    assert len({f.id for f in fused}) == len(fused)  # each chunk once
    assert [f.score for f in fused] == sorted((f.score for f in fused), reverse=True)
    for f in fused:  # every score is exactly the formula
        expected = sum(
            w / (k + [h.id for h in hs].index(f.id) + 1)
            for hs, w in lists.values()
            if w > 0 and f.id in {h.id for h in hs}
        )
        assert f.score == pytest.approx(expected)
    assert reciprocal_rank_fusion(lists, k=k, limit=limit) == fused  # deterministic
