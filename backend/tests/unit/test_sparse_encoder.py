"""Sparse (keyword) encoders: the contract for BM25 and the fake, and what is specific to
BM25 (TASK-07.04). The BM25 files (< 1 MB) are cached in the repository's model_cache/."""

from pathlib import Path

import pytest

from app.config.settings import EmbeddingSettings
from app.rag.embeddings import EmbeddingRequestError, EmbeddingUnavailableError
from app.rag.embeddings.base import SparseVector
from app.rag.embeddings.sparse import (
    Bm25Encoder,
    FakeSparseEncoder,
    SparseEncoder,
    _to_sparse,
    create_sparse_encoder,
)

pytestmark = pytest.mark.anyio

MODEL_CACHE = str(Path(__file__).resolve().parents[3] / "model_cache")
TEXT = "Employees receive twenty five vacation days per year."


@pytest.fixture(scope="module")
def bm25() -> Bm25Encoder:
    return Bm25Encoder("Qdrant/bm25", cache_dir=MODEL_CACHE)


@pytest.fixture(params=["bm25", "fake"])
def encoder(request: pytest.FixtureRequest, bm25: Bm25Encoder) -> SparseEncoder:
    return bm25 if request.param == "bm25" else FakeSparseEncoder()


def is_loaded(encoder: Bm25Encoder) -> bool:
    return encoder._model is not None


def weights(vector: SparseVector) -> dict[int, float]:
    return dict(zip(vector.indices, vector.values, strict=True))


# --- the contract ---------------------------------------------------------------------------


async def test_it_is_a_sparse_encoder(encoder: SparseEncoder) -> None:
    assert isinstance(encoder, SparseEncoder)


async def test_normal_text_gives_a_non_empty_vector(encoder: SparseEncoder) -> None:
    [vector] = await encoder.encode_documents([TEXT])
    assert len(vector.indices) >= 5
    assert all(i >= 0 for i in vector.indices)
    assert all(v > 0 for v in vector.values)
    assert list(vector.indices) == sorted(set(vector.indices))  # unique, ordered


async def test_one_vector_per_text_in_order(encoder: SparseEncoder) -> None:
    texts = ["alpha policy", "beta travel", "gamma salary"]
    together = await encoder.encode_documents(texts)
    alone = [(await encoder.encode_documents([t]))[0] for t in texts]
    assert together == alone
    assert await encoder.encode_documents([]) == []


async def test_empty_text_gives_an_empty_vector(encoder: SparseEncoder) -> None:
    for text in ("", "   ", "the and of"):
        [vector] = await encoder.encode_documents([text])
        assert vector == SparseVector((), ())


async def test_the_same_word_has_the_same_id_everywhere(encoder: SparseEncoder) -> None:
    first, second = await encoder.encode_documents(["vacation policy", "payroll vacation"])
    query = await encoder.encode_query("vacation")
    assert set(first.indices) & set(second.indices) == set(query.indices)
    assert len(query.indices) == 1


async def test_case_does_not_matter(encoder: SparseEncoder) -> None:
    upper, lower = await encoder.encode_documents(["Vacation POLICY", "vacation policy"])
    assert upper == lower


async def test_queries_weigh_each_distinct_term_once(encoder: SparseEncoder) -> None:
    query = await encoder.encode_query("vacation vacation days")
    assert len(query.indices) == 2
    assert set(query.values) == {1.0}


async def test_encoding_is_deterministic(encoder: SparseEncoder) -> None:
    assert await encoder.encode_documents([TEXT]) == await encoder.encode_documents([TEXT])


# --- BM25 specifics -------------------------------------------------------------------------


async def test_bm25_stems_words(bm25: Bm25Encoder) -> None:
    plural, singular = await bm25.encode_documents(["vacations", "vacation"])
    assert plural.indices == singular.indices


async def test_bm25_repetition_saturates(bm25: Bm25Encoder) -> None:
    """Term frequency counts, but with diminishing returns (BM25's k)."""
    once, three, ten = await bm25.encode_documents(
        ["vacation " + "x " * 9, "vacation " * 3 + "x " * 7, "vacation " * 10]
    )
    term = (await bm25.encode_query("vacation")).indices[0]
    w1, w3, w10 = weights(once)[term], weights(three)[term], weights(ten)[term]
    assert w1 < w3 < w10
    assert (w10 - w3) / 7 < (w3 - w1) / 2  # each extra repetition adds less


async def test_bm25_loads_on_first_use_and_releases() -> None:
    encoder = Bm25Encoder("Qdrant/bm25", cache_dir=MODEL_CACHE)
    assert not is_loaded(encoder)
    await encoder.encode_query("x")
    assert is_loaded(encoder)
    await encoder.aclose()
    assert not is_loaded(encoder)


async def test_nothing_to_encode_loads_nothing() -> None:
    encoder = Bm25Encoder("Qdrant/bm25", cache_dir=MODEL_CACHE)
    assert await encoder.encode_documents([]) == []
    assert not is_loaded(encoder)


async def test_a_wrong_number_of_vectors_is_refused() -> None:
    class Short:
        def passage_embed(self, texts: list[str]) -> list[object]:
            return []

    encoder = Bm25Encoder("Qdrant/bm25", cache_dir=MODEL_CACHE)
    encoder._model = Short()  # type: ignore[assignment]
    with pytest.raises(EmbeddingRequestError, match="0 vectors for 2 texts"):
        await encoder.encode_documents(["a", "b"])


@pytest.mark.parametrize(
    ("model", "language"), [("no-such/sparse", "english"), ("Qdrant/bm25", "klingon")]
)
async def test_an_unknown_model_or_language_is_a_request_error(model: str, language: str) -> None:
    with pytest.raises(EmbeddingRequestError):
        await Bm25Encoder(model, cache_dir=MODEL_CACHE, language=language).encode_query("x")


async def test_a_failed_download_is_temporary(monkeypatch: pytest.MonkeyPatch) -> None:
    import fastembed

    def offline(*args: object, **kwargs: object) -> None:
        raise OSError("network unreachable")

    monkeypatch.setattr(fastembed, "SparseTextEmbedding", offline)
    with pytest.raises(EmbeddingUnavailableError):
        await Bm25Encoder("Qdrant/bm25", cache_dir=MODEL_CACHE).encode_query("x")


def test_settings_choose_the_model_and_language() -> None:
    encoder = create_sparse_encoder(
        EmbeddingSettings(cache_dir="c", sparse_language="german", sparse_model="Qdrant/bm25")
    )
    assert isinstance(encoder, Bm25Encoder)
    assert (encoder._model_name, encoder._cache_dir, encoder._language) == (
        "Qdrant/bm25",
        "c",
        "german",
    )
    assert encoder._model is None


def test_a_repeated_term_id_is_refused() -> None:
    with pytest.raises(EmbeddingRequestError, match="repeated"):
        _to_sparse([3, 3], [1.0, 2.0])
    assert _to_sparse([9, 2], [0.5, 1.5]) == SparseVector((2, 9), (1.5, 0.5))
