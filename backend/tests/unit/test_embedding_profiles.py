"""Embedding profiles: naming, pinning and the configuration checks (TASK-07.02)."""

import re
from collections.abc import Iterator

import pytest
import structlog
from pydantic import ValidationError

from app.config import Settings
from app.config.settings import EmbeddingSettings, QdrantSettings
from app.rag.embeddings.profiles import (
    EMBEDDING_PROFILE_MISMATCH,
    EmbeddingConfigurationError,
    EmbeddingProfile,
    ProfileMismatchError,
    ProfileRegistry,
    check_embedding_configuration,
    known_dimensions,
)
from app.workers import celery_app as celery_module
from app.workers import runtime


def settings(**embeddings: object) -> Settings:
    return Settings(
        _env_file=None,
        embeddings=EmbeddingSettings(**embeddings),  # type: ignore[arg-type]
        qdrant=QdrantSettings(collection_prefix="cortex_"),
    )


# --- profiles and collection names ----------------------------------------------------------


def test_the_profile_comes_from_the_settings() -> None:
    profile = EmbeddingProfile.from_settings(EmbeddingSettings(profile_version=3))
    assert profile == EmbeddingProfile(
        name="bge-small-en-v1.5__384__v3",
        provider="fastembed",
        model="BAAI/bge-small-en-v1.5",
        dimensions=384,
        version=3,
    )


def test_collection_names_are_readable_safe_and_distinct() -> None:
    registry = ProfileRegistry(settings())
    name = registry.collection_name(registry.active)

    assert re.fullmatch(r"cortex_bge_small_en_v1_5_384_v1_[0-9a-f]{8}", name)
    assert re.fullmatch(r"[a-z0-9_]+", name)
    assert name == registry.collection_name(registry.active)  # stable
    # Names that slug alike still get different collections.
    a = EmbeddingProfile("model-a__8__v1", "fastembed", "m", 8, 1).collection_name("p_")
    b = EmbeddingProfile("model_a__8__v1", "fastembed", "m", 8, 1).collection_name("p_")
    assert a != b
    # A new version is a new collection.
    v2 = ProfileRegistry(settings(profile_version=2)).active
    assert registry.collection_name(v2) != name


# --- pinning --------------------------------------------------------------------------------


def test_the_active_profile_is_served() -> None:
    registry = ProfileRegistry(settings())
    assert registry.require("bge-small-en-v1.5__384__v1") is registry.active


@pytest.mark.parametrize(
    "pinned", ["bge-small-en-v1.5__384__v2", "text-embedding-3-small__1536__v1", ""]
)
def test_any_other_profile_is_refused(pinned: str) -> None:
    with pytest.raises(ProfileMismatchError) as caught:
        ProfileRegistry(settings()).require(pinned)
    assert caught.value.code == EMBEDDING_PROFILE_MISMATCH
    assert repr(pinned) in caught.value.message
    assert "bge-small-en-v1.5__384__v1" in caught.value.message
    assert "reindexed" in caught.value.message


# --- dimensions -----------------------------------------------------------------------------


def test_an_existing_collection_must_have_the_profiles_size() -> None:
    registry = ProfileRegistry(settings())
    registry.check_collection(registry.active, 384)
    with pytest.raises(EmbeddingConfigurationError, match="holds 768-dimensional"):
        registry.check_collection(registry.active, 768)


def test_fastembed_dimensions_are_known_without_a_download() -> None:
    assert known_dimensions(EmbeddingSettings()) == 384
    assert known_dimensions(EmbeddingSettings(model="baai/BGE-SMALL-en-v1.5")) == 384


def test_a_remote_models_dimensions_are_not_known_in_advance() -> None:
    remote = EmbeddingSettings(provider="openai_compatible", base_url="https://e.example/v1")
    assert known_dimensions(remote) is None


def test_an_unsupported_local_model_is_refused() -> None:
    with pytest.raises(EmbeddingConfigurationError, match="not supported"):
        known_dimensions(EmbeddingSettings(model="nobody/no-such-model"))


def test_wrong_dimensions_are_refused() -> None:
    with pytest.raises(EmbeddingConfigurationError, match="makes 384-dimensional"):
        check_embedding_configuration(settings(dimensions=768))


def test_a_working_configuration_passes() -> None:
    assert check_embedding_configuration(settings()).dimensions == 384
    remote = settings(
        provider="openai_compatible", base_url="https://e.example/v1", dimensions=1536
    )
    assert check_embedding_configuration(remote).dimensions == 1536


def test_a_remote_provider_without_a_url_is_refused() -> None:
    with pytest.raises(EmbeddingConfigurationError, match="base_url"):
        check_embedding_configuration(settings(provider="openai_compatible"))


def test_a_profile_name_must_fit_its_column() -> None:
    EmbeddingSettings(model="org/" + "m" * 100)  # 100 + "__384__v1" = 109: fits
    with pytest.raises(ValidationError, match="longer than 120"):
        EmbeddingSettings(model="org/" + "m" * 112)


# --- the worker refuses to start ------------------------------------------------------------


@pytest.fixture
def configured() -> Iterator[None]:
    yield
    runtime.configure(Settings(_env_file=None))


@pytest.mark.usefixtures("configured")
def test_a_worker_with_wrong_dimensions_does_not_start() -> None:
    runtime.configure(settings(dimensions=768))
    with structlog.testing.capture_logs() as logs, pytest.raises(SystemExit) as caught:
        celery_module._check_embedding_configuration()
    assert caught.value.code == 1
    assert any(
        entry["event"] == "worker.embedding_configuration_invalid"
        and entry["log_level"] == "critical"
        for entry in logs
    )


@pytest.mark.usefixtures("configured")
def test_a_worker_with_a_good_configuration_starts() -> None:
    runtime.configure(settings())
    with structlog.testing.capture_logs() as logs:
        celery_module._check_embedding_configuration()
    assert any(entry["event"] == "worker.embedding_profile" for entry in logs)


def test_the_check_runs_when_a_worker_starts() -> None:
    from celery import signals

    receivers = [ref() for _, ref in signals.worker_init.receivers]
    assert celery_module._check_embedding_configuration in receivers
