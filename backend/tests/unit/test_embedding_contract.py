"""The contract every embedding provider keeps, run against the fake and the local
fastembed model (TASK-07.01); plus what is specific to each.

The local model (67 MB) is downloaded once into the repository's ``model_cache/`` (ignored
by git; cached in CI).
"""

import math
from pathlib import Path

import pytest

from app.config.settings import EmbeddingSettings
from app.rag.chunking.tokens import TokenizerCounter
from app.rag.embeddings import (
    EmbeddingProvider,
    EmbeddingRequestError,
    EmbeddingUnavailableError,
    FakeEmbedder,
    create_embedding_provider,
)
from app.rag.embeddings import local as local_module
from app.rag.embeddings.local import FastEmbedProvider
from app.rag.embeddings.openai_compatible import OpenAICompatibleProvider

pytestmark = pytest.mark.anyio

MODEL_CACHE = str(Path(__file__).resolve().parents[3] / "model_cache")
MODEL = "BAAI/bge-small-en-v1.5"


def is_loaded(provider: FastEmbedProvider) -> bool:
    return provider._model is not None


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (
        math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    )


@pytest.fixture(scope="module")
def local_provider() -> FastEmbedProvider:
    return FastEmbedProvider(MODEL, 384, cache_dir=MODEL_CACHE, batch_size=4)


@pytest.fixture(params=["fake", "local"])
def provider(
    request: pytest.FixtureRequest, local_provider: FastEmbedProvider
) -> EmbeddingProvider:
    return FakeEmbedder(384) if request.param == "fake" else local_provider


# --- the contract ---------------------------------------------------------------------------


async def test_it_is_an_embedding_provider(provider: EmbeddingProvider) -> None:
    assert isinstance(provider, EmbeddingProvider)
    assert provider.dimensions == 384


async def test_one_vector_per_text_of_the_configured_size(provider: EmbeddingProvider) -> None:
    vectors = await provider.embed_documents(["first text", "second text", "third"])
    assert len(vectors) == 3
    assert all(len(v) == 384 for v in vectors)
    assert all(isinstance(x, float) for x in vectors[0])


async def test_nothing_in_nothing_out(provider: EmbeddingProvider) -> None:
    assert await provider.embed_documents([]) == []


async def test_order_and_batching_do_not_change_the_vectors(provider: EmbeddingProvider) -> None:
    texts = [f"Policy number {i} covers travel." for i in range(6)]  # more than one batch
    together = await provider.embed_documents(texts)
    alone = [(await provider.embed_documents([t]))[0] for t in reversed(texts)][::-1]
    for a, b in zip(together, alone, strict=True):
        assert cosine(a, b) > 0.9999


async def test_the_same_text_always_gives_the_same_vector(provider: EmbeddingProvider) -> None:
    first = await provider.embed_query("How many vacation days do I get?")
    second = await provider.embed_query("How many vacation days do I get?")
    assert cosine(first, second) > 0.9999


async def test_vectors_are_unit_length(provider: EmbeddingProvider) -> None:
    for vector in await provider.embed_documents(["some words here", "x"]):
        assert math.isclose(math.sqrt(sum(v * v for v in vector)), 1.0, rel_tol=1e-4)


async def test_a_related_passage_is_closer_than_an_unrelated_one(
    provider: EmbeddingProvider,
) -> None:
    query = await provider.embed_query("vacation days for employees")
    related, unrelated = await provider.embed_documents(
        [
            "Employees receive twenty five vacation days per year.",
            "The server rack in the basement needs new network cables.",
        ]
    )
    assert cosine(query, related) > cosine(query, unrelated)


# --- the fake -------------------------------------------------------------------------------


async def test_the_fake_is_the_same_in_every_instance() -> None:
    assert FakeEmbedder(16).vector("Same words") == FakeEmbedder(16).vector("same WORDS")


async def test_the_fake_gives_a_unit_vector_for_text_without_words() -> None:
    assert FakeEmbedder(8).vector("... !!") == [1.0] + [0.0] * 7


def test_the_fake_needs_at_least_two_dimensions() -> None:
    with pytest.raises(ValueError, match="dimensions"):
        FakeEmbedder(1)


# --- the local model ------------------------------------------------------------------------


async def test_the_local_model_is_loaded_only_when_first_used() -> None:
    provider = FastEmbedProvider(MODEL, 384, cache_dir=MODEL_CACHE)
    assert not is_loaded(provider)
    await provider.embed_query("now")
    assert is_loaded(provider)
    await provider.aclose()
    assert not is_loaded(provider)


async def test_wrong_dimensions_in_the_settings_are_caught(
    local_provider: FastEmbedProvider,
) -> None:
    wrong = FastEmbedProvider(MODEL, 768, cache_dir=MODEL_CACHE)
    wrong._model = await local_provider._loaded()  # reuse the loaded model: no second load
    with pytest.raises(EmbeddingRequestError, match="384 dimensions; 768 are configured"):
        await wrong.embed_documents(["x"])


async def test_an_unknown_model_is_a_request_error() -> None:
    with pytest.raises(EmbeddingRequestError, match="not available"):
        await FastEmbedProvider("no-such/model", 384, cache_dir=MODEL_CACHE).embed_query("x")


async def test_a_failed_download_is_temporary(monkeypatch: pytest.MonkeyPatch) -> None:
    import fastembed

    def offline(*args: object, **kwargs: object) -> None:
        raise OSError("network unreachable")

    monkeypatch.setattr(fastembed, "TextEmbedding", offline)
    with pytest.raises(EmbeddingUnavailableError):
        await FastEmbedProvider(MODEL, 384, cache_dir=MODEL_CACHE).embed_query("x")


async def test_the_memory_arena_setting_reaches_onnx(monkeypatch: pytest.MonkeyPatch) -> None:
    import fastembed

    seen: dict[str, object] = {}

    class Recording:
        def __init__(self, name: str, **kwargs: object) -> None:
            seen.update(kwargs, name=name)

    monkeypatch.setattr(fastembed, "TextEmbedding", Recording)
    provider = FastEmbedProvider(MODEL, 384, cache_dir="somewhere", threads=3, memory_arena=False)
    provider._load()
    assert seen == {
        "name": MODEL,
        "cache_dir": "somewhere",
        "threads": 3,
        "enable_cpu_mem_arena": False,
    }
    assert local_module.FastEmbedProvider is FastEmbedProvider


# --- exact token counts ---------------------------------------------------------------------


async def test_the_exact_counter_counts_the_whole_text(local_provider: FastEmbedProvider) -> None:
    counter = await local_provider.token_counter()
    assert isinstance(counter, TokenizerCounter)
    assert counter.count("") == 0
    assert counter.count("hello world") == 2  # no [CLS]/[SEP]
    long_text = "word " * 2000
    assert counter.count(long_text) == 2000  # not truncated at the model's 512


async def test_the_counter_leaves_the_models_truncation_alone(
    local_provider: FastEmbedProvider,
) -> None:
    await local_provider.token_counter()
    model = await local_provider._loaded()
    assert model.model.tokenizer.truncation is not None  # type: ignore[attr-defined]
    [vector] = await local_provider.embed_documents(["word " * 2000])  # still embeds
    assert len(vector) == 384


# --- choosing a provider --------------------------------------------------------------------


def test_the_settings_choose_the_provider() -> None:
    local = create_embedding_provider(
        EmbeddingSettings(cache_dir="c", threads=2, local_batch_size=3, batch_size=50)
    )
    assert isinstance(local, FastEmbedProvider)
    assert local._batch_size == 3  # the local batch size, not the remote one
    assert local._model is None  # nothing loaded yet

    remote = create_embedding_provider(
        EmbeddingSettings(provider="openai_compatible", base_url="https://e.example/v1")
    )
    assert isinstance(remote, OpenAICompatibleProvider)


def test_the_remote_provider_needs_a_url() -> None:
    with pytest.raises(ValueError, match="base_url"):
        create_embedding_provider(EmbeddingSettings(provider="openai_compatible"))
